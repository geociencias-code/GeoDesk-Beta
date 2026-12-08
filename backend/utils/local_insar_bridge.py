"""
utils/local_insar_bridge.py
---------------------------
Puente de coordinación vía Redis entre el servicio principal de GeoDesk
(FastAPI + Celery + MintPy) y el servicio aislado `insar-worker` (Rust + ISCE2).

Regla principal:
- El servicio principal marca su actividad pesada (MintPy, ingesta, análisis ad-hoc)
  con llaves temporales `geodesk:main_busy:*` renovadas en background.
- `insar-worker` únicamente toma trabajos de `geodesk:local_insar:queue` cuando:
  1) No existe ninguna llave `geodesk:main_busy:*`,
  2) No existe `geodesk:pause_local_insar`, y
  3) La cola `geodesk_heavy` de Celery está vacía (`LLEN geodesk_heavy == 0`).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, List, Optional, Tuple

from redis import Redis

from utils.shared_storage import (
    get_existing_pair_keys,
    get_shared_dir,
    pair_key_from_granules,
)
from utils.timeseries_parquet import VOLCANOES

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constantes Redis compartidas byte-a-byte con insar-worker/src/redis_coord.rs
# ---------------------------------------------------------------------------
MAIN_BUSY_PREFIX = "geodesk:main_busy:"
QUEUE_KEY = "geodesk:local_insar:queue"
PROCESSING_KEY = "geodesk:local_insar:processing"
ENQUEUED_SET_KEY = "geodesk:local_insar:enqueued"
JOB_STATUS_PREFIX = "geodesk:local_insar:job:"
HYP3_EXHAUSTED_KEY = "geodesk:hyp3_quota_exhausted"
ACTIVE_JOB_KEY = "geodesk:local_insar:active"
WORKER_HEARTBEAT_KEY = "geodesk:local_insar:worker_heartbeat"
PAUSE_KEY = "geodesk:pause_local_insar"

DEFAULT_BBOX = [13.05, -90.17, 14.59, -87.64]  # [lat_min, lon_min, lat_max, lon_max]
_JOB_STATUS_TTL_SECONDS = 7 * 86400
_HYP3_EXHAUSTED_TTL_SECONDS = 86400


def _iso_utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _get_redis_url() -> str:
    return os.getenv(
        "REDIS_URL",
        "redis://redis:6379/0" if os.path.exists("/.dockerenv") else "redis://localhost:6379/0",
    )


def _get_redis() -> Redis:
    return Redis.from_url(_get_redis_url(), decode_responses=True, socket_timeout=5)


def is_local_insar_enabled() -> bool:
    """Retorna True si el fallback local de interferometría está habilitado."""
    raw = os.getenv("LOCAL_INSAR_FALLBACK_ENABLED", "true").strip().lower()
    return raw not in ("0", "false", "no", "off")


def is_local_worker_alive() -> bool:
    """Retorna True si el servicio insar-worker ha reportado heartbeat recientemente."""
    try:
        r = _get_redis()
        return r.exists(WORKER_HEARTBEAT_KEY) > 0
    except Exception as exc:
        logger.warning("[LocalInSAR] No se pudo verificar heartbeat en Redis: %s", exc)
        return False


@contextmanager
def mark_main_busy(label: str, ttl_seconds: int = 600) -> Iterator[None]:
    """Marca en Redis que el servicio principal está ejecutando una tarea pesada.

    Mantiene un hilo daemon que renueva el TTL cada ttl_seconds // 4 mientras el
    bloque esté activo, y elimina la llave al salir (incluso ante excepciones).
    Los errores de Redis se capturan para no interrumpir nunca MintPy.
    """
    key = f"{MAIN_BUSY_PREFIX}{uuid.uuid4().hex}"
    stop_event = threading.Event()
    payload = json.dumps(
        {
            "label": label,
            "pid": os.getpid(),
            "started_at": _iso_utc_now(),
        }
    )

    redis_client: Optional[Redis] = None
    try:
        redis_client = _get_redis()
        redis_client.set(key, payload, ex=ttl_seconds)
    except Exception as exc:
        logger.warning("[LocalInSAR] No se pudo activar marca main_busy (%s): %s", label, exc)
        redis_client = None

    refresh_interval = max(15, ttl_seconds // 4)

    def _keepalive() -> None:
        while not stop_event.wait(refresh_interval):
            try:
                client = redis_client or _get_redis()
                client.set(key, payload, ex=ttl_seconds)
            except Exception as exc:
                logger.debug("[LocalInSAR] Error renovando TTL de %s: %s", key, exc)

    thread: Optional[threading.Thread] = None
    if redis_client is not None:
        thread = threading.Thread(
            target=_keepalive,
            name=f"main-busy-{label[:24]}",
            daemon=True,
        )
        thread.start()

    try:
        yield
    finally:
        stop_event.set()
        if thread is not None:
            thread.join(timeout=1.0)
        try:
            client = redis_client or _get_redis()
            client.delete(key)
        except Exception as exc:
            logger.debug("[LocalInSAR] Error eliminando marca %s: %s", key, exc)


def compute_group_bbox(track: int, frame: int, margin_deg: float = 0.15) -> List[float]:
    """Calcula el bounding box [lat_min, lon_min, lat_max, lon_max] que cubre
    todos los volcanes registrados para un (track, frame) con margen de seguridad.
    """
    lat_mins: List[float] = []
    lon_mins: List[float] = []
    lat_maxs: List[float] = []
    lon_maxs: List[float] = []

    for config in VOLCANOES.values():
        if int(config["track"]) == int(track) and int(config["frame"]) == int(frame):
            bbox = config.get("bbox")
            if bbox and len(bbox) == 4:
                lat_mins.append(float(min(bbox[0], bbox[2])))
                lat_maxs.append(float(max(bbox[0], bbox[2])))
                lon_mins.append(float(min(bbox[1], bbox[3])))
                lon_maxs.append(float(max(bbox[1], bbox[3])))

    if not lat_mins:
        return list(DEFAULT_BBOX)

    return [
        round(min(lat_mins) - margin_deg, 4),
        round(min(lon_mins) - margin_deg, 4),
        round(max(lat_maxs) + margin_deg, 4),
        round(max(lon_maxs) + margin_deg, 4),
    ]


def get_local_job_status(job_id: str) -> Optional[dict]:
    """Lee el estado JSON de un trabajo local desde Redis."""
    try:
        r = _get_redis()
        raw = r.get(f"{JOB_STATUS_PREFIX}{job_id}")
        if not raw:
            return None
        return json.loads(raw)
    except Exception as exc:
        logger.warning("[LocalInSAR] Error leyendo estado del job %s: %s", job_id, exc)
        return None


def enqueue_local_insar_pairs(
    pairs: List[Tuple[str, str]],
    track: int,
    frame: int,
    year: int,
    looks: str = "20x4",
) -> List[str]:
    """Encola pares faltantes para procesamiento local en `insar-worker`.

    - Marca `geodesk:hyp3_quota_exhausted` por 24h.
    - Omite pares cuyo ZIP ya exista en `shared/`.
    - Deduplica contra `geodesk:local_insar:enqueued` (permitiendo reencolar si el
      intento previo terminó en estado `failed`).
    - Retorna la lista de `job_id` asociados a los pares faltantes.
    """
    if not pairs:
        return []

    r = _get_redis()
    now_iso = _iso_utc_now()
    r.set(HYP3_EXHAUSTED_KEY, now_iso, ex=_HYP3_EXHAUSTED_TTL_SECONDS)

    shared_dir = get_shared_dir(track, frame, year)
    shared_dir.mkdir(parents=True, exist_ok=True)
    existing_keys = get_existing_pair_keys(track, frame, year)
    bbox = compute_group_bbox(track, frame)

    job_ids: List[str] = []

    for g1, g2 in pairs:
        pair_key = pair_key_from_granules(g1, g2)
        if pair_key and pair_key in existing_keys:
            logger.info("[LocalInSAR] Par %s ya existe en disco (%s); omitiendo.", pair_key, shared_dir)
            continue

        effective_key = pair_key or f"{g1[:16]}_{g2[:16]}"
        job_id = f"local_{track}_{frame}_{year}_{effective_key}"

        added = r.sadd(ENQUEUED_SET_KEY, job_id)
        should_enqueue = bool(added)

        if not should_enqueue:
            prev_status = get_local_job_status(job_id)
            if prev_status and prev_status.get("status") == "failed":
                logger.info("[LocalInSAR] Job previo %s estaba 'failed'; reencolando.", job_id)
                should_enqueue = True
            else:
                logger.info("[LocalInSAR] Job %s ya estaba encolado; esperando el existente.", job_id)

        if should_enqueue:
            payload = {
                "job_id": job_id,
                "track": int(track),
                "frame": int(frame),
                "year": int(year),
                "granule1": g1,
                "granule2": g2,
                "pair_key": effective_key,
                "looks": looks,
                "bbox": bbox,
                "output_dir": str(shared_dir),
                "enqueued_at": now_iso,
            }
            initial_status = {
                "job_id": job_id,
                "status": "queued",
                "progress": 0,
                "stage": "queued",
                "pair_key": effective_key,
                "granule1": g1,
                "granule2": g2,
                "track": int(track),
                "frame": int(frame),
                "year": int(year),
                "output_zip": None,
                "error": None,
                "updated_at": now_iso,
            }
            r.set(
                f"{JOB_STATUS_PREFIX}{job_id}",
                json.dumps(initial_status),
                ex=_JOB_STATUS_TTL_SECONDS,
            )
            r.rpush(QUEUE_KEY, json.dumps(payload))
            logger.info("[LocalInSAR] Encolado par %s -> %s", effective_key, job_id)

        job_ids.append(job_id)

    return job_ids


def set_local_worker_paused(paused: bool) -> None:
    """Activa o desactiva la pausa global del servicio `insar-worker` en Redis."""
    r = _get_redis()
    if paused:
        r.set(PAUSE_KEY, _iso_utc_now())
    else:
        r.delete(PAUSE_KEY)


def get_local_worker_overview() -> dict:
    """Devuelve un resumen del estado del worker local y coordinación en Redis."""
    overview = {
        "enabled": is_local_insar_enabled(),
        "worker_alive": False,
        "paused": False,
        "active_job": None,
        "queue_len": 0,
        "processing_len": 0,
        "main_busy_count": 0,
        "main_queue_len": 0,
        "hyp3_quota_exhausted": None,
        "error": None,
    }
    try:
        r = _get_redis()
        overview["worker_alive"] = r.exists(WORKER_HEARTBEAT_KEY) > 0
        overview["paused"] = r.exists(PAUSE_KEY) > 0
        overview["queue_len"] = int(r.llen(QUEUE_KEY))
        overview["processing_len"] = int(r.llen(PROCESSING_KEY))
        overview["main_queue_len"] = int(r.llen("geodesk_heavy"))
        overview["hyp3_quota_exhausted"] = r.get(HYP3_EXHAUSTED_KEY)

        active_raw = r.get(ACTIVE_JOB_KEY)
        if active_raw:
            try:
                overview["active_job"] = json.loads(active_raw)
            except Exception:
                overview["active_job"] = active_raw

        busy_keys = list(r.scan_iter(match=f"{MAIN_BUSY_PREFIX}*", count=100))
        overview["main_busy_count"] = len(busy_keys)
    except Exception as exc:
        overview["error"] = str(exc)

    return overview
