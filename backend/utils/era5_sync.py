"""
utils/era5_sync.py
------------------
Coordinación y protección para descargas de reanálisis meteorológico ERA5
(PyAPS + ECMWF CDS) ejecutadas en paralelo por workers de Celery.

Evita que múltiples procesos MintPy concurrentes dupliquen exactamente las
mismas solicitudes a `cds.climate.copernicus.eu` cuando comparten la caché en
`/app/mintpy_results/weather/ERA5/`, y aplica timeouts acotados + circuit
breaker en Redis para caer de forma controlada al método `height_correlation` si
CDS está saturado.
"""
from __future__ import annotations

import logging
import math
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

from redis import Redis

logger = logging.getLogger(__name__)

ERA5_LOCK_KEY = "geodesk:era5_download_lock"
ERA5_DEGRADED_KEY = "geodesk:era5_cds_degraded"

ERA5_LOCK_TTL_SECONDS = int(os.getenv("ERA5_LOCK_TTL_SECONDS", "300"))
ERA5_LOCK_WAIT_SECONDS = int(os.getenv("ERA5_LOCK_WAIT_SECONDS", "2400"))
ERA5_CDS_FILE_TIMEOUT_SECONDS = int(os.getenv("ERA5_CDS_FILE_TIMEOUT_SECONDS", "420"))
ERA5_CDS_TOTAL_TIMEOUT_SECONDS = int(os.getenv("ERA5_CDS_TOTAL_TIMEOUT_SECONDS", "1800"))
ERA5_CDS_COOLDOWN_SECONDS = int(os.getenv("ERA5_CDS_COOLDOWN_SECONDS", "3600"))

_PRESSURE_LEVELS = [
    "1", "2", "3", "5", "7", "10", "20", "30", "50",
    "70", "100", "125", "150", "175", "200", "225",
    "250", "300", "350", "400", "450", "500", "550",
    "600", "650", "700", "750", "775", "800", "825",
    "850", "875", "900", "925", "950", "975", "1000",
]

_LUA_REFRESH = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('expire', KEYS[1], tonumber(ARGV[2]))
end
return 0
"""

_LUA_RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


def _get_redis_url() -> str:
    return os.getenv(
        "REDIS_URL",
        "redis://redis:6379/0" if os.path.exists("/.dockerenv") else "redis://localhost:6379/0",
    )


def _get_redis() -> Redis:
    return Redis.from_url(_get_redis_url(), decode_responses=True, socket_timeout=5)


def _atomic_refresh(client: Redis, key: str, token: str, ttl_s: int) -> bool:
    if hasattr(client, "eval"):
        try:
            res = client.eval(_LUA_REFRESH, 1, key, token, str(ttl_s))
            return bool(res)
        except NotImplementedError:
            pass
    if client.get(key) == token:
        return bool(client.expire(key, ttl_s))
    return False


def _atomic_release(client: Redis, key: str, token: str) -> None:
    if hasattr(client, "eval"):
        try:
            client.eval(_LUA_RELEASE, 1, key, token)
            return
        except NotImplementedError:
            pass
    if client.get(key) == token:
        client.delete(key)


def is_era5_cds_degraded() -> Optional[str]:
    """Retorna el motivo si el circuit breaker de ECMWF CDS está activo."""
    try:
        r = _get_redis()
        val = r.get(ERA5_DEGRADED_KEY)
        return str(val) if val else None
    except Exception as exc:
        logger.debug("[ERA5] No se pudo consultar estado CDS en Redis: %s", exc)
        return None


def mark_era5_cds_degraded(reason: str, cooldown_seconds: Optional[int] = None) -> None:
    """Marca temporalmente en Redis que ECMWF CDS excedió el timeout configurado."""
    ttl = ERA5_CDS_COOLDOWN_SECONDS if cooldown_seconds is None else int(cooldown_seconds)
    try:
        r = _get_redis()
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        r.set(ERA5_DEGRADED_KEY, f"{stamp}: {reason}"[:500], ex=max(1, ttl))
    except Exception as exc:
        logger.debug("[ERA5] No se pudo registrar estado degradado CDS en Redis: %s", exc)


def clear_era5_cds_degraded() -> None:
    """Limpia manualmente la marca de degradación CDS en Redis."""
    try:
        r = _get_redis()
        r.delete(ERA5_DEGRADED_KEY)
    except Exception as exc:
        logger.debug("[ERA5] No se pudo limpiar estado degradado CDS en Redis: %s", exc)


@contextmanager
def acquire_era5_lock(
    label: str,
    ttl_seconds: Optional[int] = None,
    wait_seconds: Optional[int] = None,
    poll_interval: float = 2.0,
) -> Iterator[bool]:
    """Serializa el acceso al paso ERA5/PyAPS mediante un lock distribuido en Redis.

    Si Redis no está disponible, permite continuar en modo degradado (fallback
    gracioso). Si el lock permanece ocupado más allá de `wait_seconds`, lanza
    `TimeoutError` para evitar stampedes simultáneos contra ECMWF CDS.
    """
    ttl = max(1, ERA5_LOCK_TTL_SECONDS if ttl_seconds is None else int(ttl_seconds))
    max_wait = max(0.0, float(ERA5_LOCK_WAIT_SECONDS if wait_seconds is None else wait_seconds))
    token = uuid.uuid4().hex
    payload_client: Optional[Redis] = None
    acquired = False

    deadline = time.monotonic() + max_wait
    try:
        payload_client = _get_redis()
        while True:
            if payload_client.set(ERA5_LOCK_KEY, token, ex=ttl, nx=True):
                acquired = True
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timeout esperando lock ERA5 en Redis tras {max_wait:.0f}s ({label})."
                )
            time.sleep(min(poll_interval, remaining))
    except TimeoutError:
        raise
    except Exception as exc:
        logger.warning(
            "[ERA5] Redis no disponible para lock (%s), continuando sin bloqueo: %s",
            label,
            exc,
        )
        payload_client = None
        acquired = False

    stop_event = threading.Event()
    thread: Optional[threading.Thread] = None
    if acquired and payload_client is not None:
        refresh_interval = max(0.2, min(60.0, ttl / 4.0))

        def _keepalive() -> None:
            while not stop_event.wait(refresh_interval):
                try:
                    client = payload_client or _get_redis()
                    if not _atomic_refresh(client, ERA5_LOCK_KEY, token, ttl):
                        break
                except Exception as exc:
                    logger.debug("[ERA5] Error renovando lock ERA5 (%s): %s", label, exc)

        thread = threading.Thread(
            target=_keepalive,
            name=f"era5-lock-{label[:24]}",
            daemon=True,
        )
        thread.start()

    try:
        yield acquired
    finally:
        stop_event.set()
        if thread is not None:
            thread.join(timeout=1.0)
        if acquired and payload_client is not None:
            try:
                _atomic_release(payload_client, ERA5_LOCK_KEY, token)
            except Exception as exc:
                logger.debug("[ERA5] Error liberando lock ERA5 (%s): %s", label, exc)


def _create_cds_client():
    import cdsapi

    cds_url = os.getenv("ERA5_URL", "https://cds.climate.copernicus.eu/api")
    cds_key = os.getenv("ERA5_KEY")
    rc_file = os.path.expanduser("~/.cdsapirc")
    common = dict(wait_until_complete=False, timeout=60, retry_max=3, sleep_max=15)
    if os.path.isfile(rc_file):
        return cdsapi.Client(**common)
    if cds_key:
        return cdsapi.Client(url=cds_url, key=cds_key, **common)
    return cdsapi.Client(**common)


def _cleanup_part(path: str) -> None:
    if os.path.exists(path):
        try:
            os.unlink(path)
        except OSError:
            pass


def download_era5_grib_bounded(
    day: str,
    hr: str,
    fname: str,
    snwe: Optional[Tuple[int, int, int, int]] = None,
    humidity: str = "Q",
    file_timeout_s: Optional[float] = None,
    total_deadline: Optional[float] = None,
    client_factory: Optional[Callable[[], Any]] = None,
) -> str:
    """Descarga un archivo GRIB de ERA5 con timeout acotado y escritura atómica."""
    if os.path.exists(fname) and os.path.getsize(fname) > 0:
        return fname

    degraded_reason = is_era5_cds_degraded()
    if degraded_reason:
        raise TimeoutError(
            f"ECMWF CDS en enfriamiento por lentitud previa: {degraded_reason}"
        )

    file_timeout = float(
        ERA5_CDS_FILE_TIMEOUT_SECONDS if file_timeout_s is None else file_timeout_s
    )
    deadline = time.monotonic() + max(0.01, file_timeout)
    if total_deadline is not None:
        deadline = min(deadline, total_deadline)

    if time.monotonic() >= deadline:
        reason = f"Presupuesto total de tiempo agotado antes de solicitar {os.path.basename(fname)}"
        mark_era5_cds_degraded(reason)
        raise TimeoutError(reason)

    humidparam = "specific_humidity" if humidity == "Q" else "relative_humidity"
    indict: Dict[str, Any] = {
        "product_type": ["reanalysis"],
        "variable": ["geopotential", "temperature", humidparam],
        "year": [f"{day[0:4]}"],
        "month": [f"{day[4:6]}"],
        "day": [f"{day[6:8]}"],
        "time": [f"{hr}:00"],
        "pressure_level": _PRESSURE_LEVELS,
        "data_format": "grib",
    }
    if snwe is not None:
        s, n, w, e = snwe
        indict["area"] = [n, w, s, e]

    parent_dir = os.path.dirname(os.path.abspath(fname))
    os.makedirs(parent_dir, exist_ok=True)
    tmp_path = f"{fname}.{os.getpid()}.part"
    _cleanup_part(tmp_path)

    client = client_factory() if client_factory is not None else _create_cds_client()
    remote = client.retrieve("reanalysis-era5-pressure-levels", indict, target=None)

    backoffs = (2.0, 5.0, 10.0, 15.0)
    idx = 0
    try:
        if hasattr(remote, "results_ready"):
            while not remote.results_ready:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    reason = (
                        f"Timeout CDS ({file_timeout:.0f}s) esperando "
                        f"{os.path.basename(fname)}"
                    )
                    try:
                        remote.delete()
                    except Exception as del_err:
                        logger.debug("[ERA5] Error cancelando job CDS: %s", del_err)
                    _cleanup_part(tmp_path)
                    mark_era5_cds_degraded(reason)
                    raise TimeoutError(reason)
                step = backoffs[min(idx, len(backoffs) - 1)]
                time.sleep(min(step, remaining))
                idx += 1

        if hasattr(remote, "download"):
            remote.download(tmp_path)
        elif isinstance(remote, str) and os.path.exists(remote):
            if os.path.abspath(remote) != os.path.abspath(tmp_path):
                import shutil
                shutil.copy2(remote, tmp_path)
        else:
            raise RuntimeError(
                f"Objeto devuelto por CDS no soporta descarga para {os.path.basename(fname)}"
            )

        if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
            raise RuntimeError(f"Archivo GRIB vacío descargado para {fname}")

        os.replace(tmp_path, fname)
        return fname
    except Exception:
        _cleanup_part(tmp_path)
        raise


def _resolve_grib_flist(
    pa_module: Any,
    bdate: list,
    hr: str,
    filedir: str,
    model: str,
    snwe: Optional[Tuple[int, int, int, int]],
    flist: Optional[list],
) -> list:
    if flist:
        return list(flist)
    fbase = os.path.join(filedir, "ERA5")
    snwe_suffix = pa_module.utils.snwe2str(snwe) if snwe is not None else ""
    return [f"{fbase}{snwe_suffix}_{day}_{hr}.grb" for day in bdate]


@contextmanager
def patched_pyaps_ecmwf_download(
    label: str,
    total_timeout_s: Optional[int] = None,
    file_timeout_s: Optional[int] = None,
) -> Iterator[Dict[str, Optional[BaseException]]]:
    """Serializa la fase PyAPS/ERA5 entre workers y acota las descargas CDS.

    Captura cualquier excepción en `state["error"]` incluso si
    `mintpy.tropo_pyaps3.dload_grib_files` captura internamente excepciones en su
    bucle de 3 reintentos.
    """
    import pyaps3 as pa

    state: Dict[str, Optional[BaseException]] = {"error": None}
    total_budget = float(
        ERA5_CDS_TOTAL_TIMEOUT_SECONDS if total_timeout_s is None else total_timeout_s
    )

    with acquire_era5_lock(label=label):
        orig_ecmwf_dload = pa.ECMWFdload
        total_deadline = time.monotonic() + max(0.01, total_budget)

        def _bounded_ecmwf_dload(
            bdate,
            hr,
            filedir,
            model="ERA5",
            datatype="fc",
            humidity="Q",
            snwe=None,
            flist=None,
        ):
            if model != "ERA5":
                return orig_ecmwf_dload(
                    bdate,
                    hr,
                    filedir,
                    model=model,
                    datatype=datatype,
                    humidity=humidity,
                    snwe=snwe,
                    flist=flist,
                )

            if state["error"] is not None:
                raise state["error"]

            norm_snwe = snwe
            if norm_snwe is not None:
                s, n, w, e = norm_snwe
                norm_snwe = tuple(
                    int(x)
                    for x in (math.floor(s), math.ceil(n), math.floor(w), math.ceil(e))
                )

            resolved_flist = _resolve_grib_flist(
                pa, bdate, hr, filedir, model, norm_snwe, flist
            )
            try:
                for day, fname in zip(bdate, resolved_flist):
                    download_era5_grib_bounded(
                        day=day,
                        hr=hr,
                        fname=fname,
                        snwe=norm_snwe,
                        humidity=humidity,
                        file_timeout_s=file_timeout_s,
                        total_deadline=total_deadline,
                    )
            except BaseException as exc:
                state["error"] = exc
                raise

            return resolved_flist

        pa.ECMWFdload = _bounded_ecmwf_dload
        try:
            yield state
        finally:
            pa.ECMWFdload = orig_ecmwf_dload
