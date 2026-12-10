import importlib
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


class ThreadSafeFakeRedis:
    def __init__(self):
        self._lock = threading.Lock()
        self.kv = {}

    def set(self, key, val, ex=None, nx=False):
        with self._lock:
            if nx and key in self.kv:
                return False
            self.kv[key] = val
            return True

    def get(self, key):
        with self._lock:
            return self.kv.get(key)

    def delete(self, *keys):
        with self._lock:
            removed = 0
            for k in keys:
                if k in self.kv:
                    del self.kv[k]
                    removed += 1
            return removed

    def expire(self, key, ttl):
        with self._lock:
            return key in self.kv

    def exists(self, key):
        with self._lock:
            return 1 if key in self.kv else 0


def _ensure_orchestrator_deps():
    for mod_name in ("hyp3_sdk", "asf_search", "bcrypt"):
        if mod_name not in sys.modules:
            try:
                importlib.import_module(mod_name)
            except ImportError:
                sys.modules[mod_name] = types.ModuleType(mod_name)

    if "jose" not in sys.modules:
        try:
            importlib.import_module("jose")
        except ImportError:
            stub_jose = types.ModuleType("jose")
            stub_jose.JWTError = type("JWTError", (Exception,), {})
            stub_jose.jwt = SimpleNamespace(
                encode=lambda *a, **kw: "token",
                decode=lambda *a, **kw: {},
            )
            sys.modules["jose"] = stub_jose

    if "routes.mintpy_analysis" not in sys.modules:
        stub_mintpy = types.ModuleType("routes.mintpy_analysis")
        stub_mintpy._run_mintpy_pipeline = lambda *a, **kw: False
        sys.modules["routes.mintpy_analysis"] = stub_mintpy

    sol_mod = sys.modules.get("routes.solicitar_imagenes_automatico")
    if sol_mod is not None and not hasattr(sol_mod, "__file__"):
        del sys.modules["routes.solicitar_imagenes_automatico"]


class TestEra5Sync(unittest.TestCase):
    def test_acquire_era5_lock_mutual_exclusion_and_token_safety(self):
        from utils import era5_sync

        fake_r = ThreadSafeFakeRedis()
        active = 0
        max_active = 0
        entered = []
        guard = threading.Lock()
        errors = []

        def worker(name: str):
            nonlocal active, max_active
            try:
                with era5_sync.acquire_era5_lock(
                    name, ttl_seconds=5, wait_seconds=5, poll_interval=0.01
                ):
                    with guard:
                        active += 1
                        max_active = max(max_active, active)
                        entered.append(name)
                    time.sleep(0.05)
                    with guard:
                        active -= 1
            except BaseException as exc:
                errors.append(exc)

        with patch.object(era5_sync, "_get_redis", return_value=fake_r):
            t1 = threading.Thread(target=worker, args=("w1",))
            t2 = threading.Thread(target=worker, args=("w2",))
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)

            self.assertEqual(errors, [])
            self.assertEqual(sorted(entered), ["w1", "w2"])
            self.assertEqual(max_active, 1)
            self.assertIsNone(fake_r.get(era5_sync.ERA5_LOCK_KEY))

            # No debe borrar el lock si otro token lo reemplazó
            with era5_sync.acquire_era5_lock(
                "w3", ttl_seconds=5, wait_seconds=1, poll_interval=0.01
            ):
                fake_r.kv[era5_sync.ERA5_LOCK_KEY] = "foreign-token"
            self.assertEqual(fake_r.get(era5_sync.ERA5_LOCK_KEY), "foreign-token")

            # Timeout si otro worker mantiene el lock
            with self.assertRaises(TimeoutError):
                with era5_sync.acquire_era5_lock(
                    "w4", ttl_seconds=5, wait_seconds=0.05, poll_interval=0.01
                ):
                    pass

    def test_download_era5_grib_bounded_cache_atomic_write_and_timeout(self):
        from utils import era5_sync

        fake_r = ThreadSafeFakeRedis()

        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            cached = base / "cached.grb"
            cached.write_bytes(b"GRIB_DATA")

            # 1) Hit de caché funciona incluso con circuit-breaker activo
            with patch.object(era5_sync, "_get_redis", return_value=fake_r):
                era5_sync.mark_era5_cds_degraded("slow cds", cooldown_seconds=60)
                should_not_call = MagicMock(side_effect=AssertionError("CDS called on cache hit"))
                out = era5_sync.download_era5_grib_bounded(
                    "20260819", "12", str(cached), client_factory=should_not_call
                )
                self.assertEqual(out, str(cached))
                era5_sync.clear_era5_cds_degraded()

            # 2) Descarga atómica exitosa (.part -> archivo final sin residuos)
            target = base / "ERA5_20260831_12.grb"

            class OkRemote:
                def __init__(self):
                    self.polls = 0
                    self.download_path = None

                @property
                def results_ready(self):
                    self.polls += 1
                    return self.polls >= 2

                def download(self, dst):
                    self.download_path = dst
                    Path(dst).write_bytes(b"NEW_GRIB_BYTES")

            ok_remote = OkRemote()
            ok_client = MagicMock()
            ok_client.retrieve.return_value = ok_remote

            with patch.object(era5_sync, "_get_redis", return_value=fake_r):
                out = era5_sync.download_era5_grib_bounded(
                    "20260831",
                    "12",
                    str(target),
                    snwe=(13, 15, -90, -88),
                    file_timeout_s=5,
                    client_factory=lambda: ok_client,
                )

            self.assertEqual(out, str(target))
            self.assertEqual(target.read_bytes(), b"NEW_GRIB_BYTES")
            self.assertTrue(str(ok_remote.download_path).endswith(".part"))
            self.assertFalse(Path(ok_remote.download_path).exists())

            # 3) Timeout cancela job en CDS, activa circuit breaker y hace fail-fast después
            slow_target = base / "ERA5_20260912_12.grb"

            class SlowRemote:
                def __init__(self):
                    self.deleted = False

                @property
                def results_ready(self):
                    return False

                def delete(self):
                    self.deleted = True

                def download(self, dst):
                    raise AssertionError("Should not download after timeout")

            slow_remote = SlowRemote()
            slow_client = MagicMock()
            slow_client.retrieve.return_value = slow_remote

            with patch.object(era5_sync, "_get_redis", return_value=fake_r):
                with self.assertRaises(TimeoutError):
                    era5_sync.download_era5_grib_bounded(
                        "20260912",
                        "12",
                        str(slow_target),
                        file_timeout_s=0.05,
                        client_factory=lambda: slow_client,
                    )

                self.assertTrue(slow_remote.deleted)
                self.assertFalse(slow_target.exists())
                self.assertFalse(list(base.glob("*.part")))
                self.assertIsNotNone(era5_sync.is_era5_cds_degraded())

                # Siguiente intento durante cooldown falla rápido sin llamar a CDS
                next_target = base / "ERA5_20260924_12.grb"
                with self.assertRaises(TimeoutError):
                    era5_sync.download_era5_grib_bounded(
                        "20260924",
                        "12",
                        str(next_target),
                        client_factory=MagicMock(
                            side_effect=AssertionError("CDS called while degraded")
                        ),
                    )

    def test_patched_pyaps_ecmwf_download_captures_error_and_restores(self):
        from utils import era5_sync

        fake_r = ThreadSafeFakeRedis()
        orig_calls = []

        def orig_ecmwf_dload(bdate, hr, filedir, model="ERA5", **kwargs):
            orig_calls.append((bdate, hr, filedir, model))
            return []

        stub_pa = types.ModuleType("pyaps3")
        stub_pa.ECMWFdload = orig_ecmwf_dload
        stub_pa.utils = SimpleNamespace(snwe2str=lambda snwe: "_N10_N20_W100_W80")

        prev_pa = sys.modules.get("pyaps3")
        sys.modules["pyaps3"] = stub_pa
        try:
            with patch.object(era5_sync, "_get_redis", return_value=fake_r), \
                 patch.object(
                     era5_sync,
                     "download_era5_grib_bounded",
                     side_effect=TimeoutError("cds slow"),
                 ) as mock_dl:
                with era5_sync.patched_pyaps_ecmwf_download("ilopango_2026") as state:
                    # Modelos distintos de ERA5 delegan a la función original
                    stub_pa.ECMWFdload(["20260819"], "12", "/tmp", model="HRES")
                    self.assertEqual(len(orig_calls), 1)

                    # Simula bucle de 3 reintentos de mintpy.tropo_pyaps3 que captura excepciones
                    for _ in range(3):
                        try:
                            stub_pa.ECMWFdload(
                                ["20260819"], "12", "/tmp", model="ERA5", snwe=(13.2, 14.1, -89.8, -88.0)
                            )
                        except Exception:
                            pass

                self.assertIsInstance(state["error"], TimeoutError)
                self.assertEqual(mock_dl.call_count, 1)

            self.assertIs(stub_pa.ECMWFdload, orig_ecmwf_dload)
            self.assertIsNone(fake_r.get(era5_sync.ERA5_LOCK_KEY))
        finally:
            if prev_pa is None:
                sys.modules.pop("pyaps3", None)
            else:
                sys.modules["pyaps3"] = prev_pa

    def test_bootstrap_reprocesses_only_unlocked_outdated_volcanoes_and_locks(self):
        _ensure_orchestrator_deps()
        from utils import shared_storage, timeseries_parquet
        ap = importlib.import_module("tasks.automated_pipeline")
        orch = importlib.import_module("tasks.orchestrator")

        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            shared_dir = base / "shared"
            shared_dir.mkdir()
            pq_dir = base / "parquet"
            pq_dir.mkdir()

            (shared_dir / "S1AA_20260426T114629_20260508T114628_VVP012_INT80_G_ueF_A6D3.zip").write_bytes(b"PK")
            (shared_dir / "S1DD_20261123T114549_20261205T114548_VVP012_INT80_G_ueF_1234.zip").write_bytes(b"PK")

            with patch.object(shared_storage, "get_shared_dir", return_value=shared_dir):
                latest_zip = shared_storage.get_latest_zip_date(128, 547, 2026)
                self.assertEqual(latest_zip, datetime(2026, 12, 5, 11, 45, 48, tzinfo=timezone.utc))

            with patch.object(timeseries_parquet, "_ensure_parquet_dir", return_value=pq_dir):
                for v_name, dt_str in (
                    ("santa_ana", "2026-05-08"),
                    ("san_miguel", "2026-05-08"),
                    ("ilopango", "2026-12-05"),
                ):
                    df = pd.DataFrame(
                        {
                            "lat": [13.7],
                            "lon": [-89.0],
                            "date": [pd.Timestamp(dt_str, tz="UTC")],
                            "deformation": [1.5],
                        }
                    )
                    timeseries_parquet.save_timeseries(df, v_name, 2026, overwrite=True)

                self.assertEqual(
                    timeseries_parquet.get_parquet_latest_date("santa_ana", 2026).date(),
                    datetime(2026, 5, 8, tzinfo=timezone.utc).date(),
                )
                self.assertEqual(
                    timeseries_parquet.get_parquet_latest_date("ilopango", 2026).date(),
                    datetime(2026, 12, 5, tzinfo=timezone.utc).date(),
                )

                fake_r = ThreadSafeFakeRedis()
                fake_r.set(ap._volcano_lock_key("san_miguel", 2026), "running-task", ex=3600)

                fake_dt = MagicMock(wraps=datetime)
                fake_dt.now.return_value = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)

                with patch.object(orch, "datetime", fake_dt), \
                     patch.object(orch, "get_track_frame_groups", return_value={(128, 547): ["santa_ana", "san_miguel", "ilopango"]}), \
                     patch.object(orch, "all_volcanoes_processed", return_value=True), \
                     patch.object(orch, "previous_year_zips_cleared", return_value=True), \
                     patch.object(orch, "_is_download_running", return_value=False), \
                     patch.object(orch, "_find_missing_pairs_for_year", return_value=[]), \
                     patch.object(orch, "get_latest_zip_date", return_value=latest_zip), \
                     patch.object(orch, "get_parquet_latest_date", side_effect=timeseries_parquet.get_parquet_latest_date), \
                     patch.object(ap, "_get_redis", return_value=fake_r), \
                     patch.object(orch, "launch_process_only") as mock_launch:
                    orch.bootstrap_historical.run()

                # Solo santa_ana está desactualizado y desbloqueado
                mock_launch.assert_called_once_with("santa_ana", 2026)

                # Verificar que pipeline_run_mintpy omite ejecución duplicada si ya tiene lock
                with patch.object(ap, "_get_redis", return_value=fake_r), \
                     patch.object(ap, "get_shared_dir", return_value=shared_dir):
                    res = ap.pipeline_run_mintpy.run(
                        {"track": 128, "frame": 547, "year": 2026}, "san_miguel"
                    )
                self.assertTrue(res.get("skipped"))
                self.assertIsNone(res.get("work_dir"))


if __name__ == "__main__":
    unittest.main()
