import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


class FakeRedis:
    def __init__(self):
        self.kv = {}
        self.sets = {}
        self.lists = {}
        self.ttls = {}

    def set(self, key, val, ex=None, nx=False):
        if nx and key in self.kv:
            return False
        self.kv[key] = val
        if ex is not None:
            self.ttls[key] = ex
        return True

    def get(self, key):
        return self.kv.get(key)

    def delete(self, *keys):
        removed = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                removed += 1
        return removed

    def exists(self, key):
        return 1 if key in self.kv else 0

    def expire(self, key, ttl):
        if key in self.kv:
            self.ttls[key] = ttl
            return True
        return False

    def sadd(self, key, val):
        s = self.sets.setdefault(key, set())
        if val in s:
            return 0
        s.add(val)
        return 1

    def rpush(self, key, val):
        lst = self.lists.setdefault(key, [])
        lst.append(val)
        return len(lst)

    def llen(self, key):
        return len(self.lists.get(key, []))

    def scan_iter(self, match="*", count=100):
        prefix = match[:-1] if match.endswith("*") else match
        for k in list(self.kv.keys()):
            if k.startswith(prefix):
                yield k


def _import_automated_pipeline():
    """Importa `tasks.automated_pipeline` aislando dependencias pesadas externas
    (hyp3_sdk, asf_search, mintpy) que no se necesitan para probar la lógica de cola.
    """
    for mod_name in ("hyp3_sdk", "asf_search", "python_jose"):
        if mod_name not in sys.modules:
            try:
                importlib.import_module(mod_name)
            except ImportError:
                sys.modules[mod_name] = types.ModuleType(mod_name)

    if "routes.mintpy_analysis" not in sys.modules:
        stub_mintpy = types.ModuleType("routes.mintpy_analysis")
        stub_mintpy._run_mintpy_pipeline = lambda *a, **kw: False
        sys.modules["routes.mintpy_analysis"] = stub_mintpy

    if "routes.solicitar_imagenes_automatico" not in sys.modules:
        stub_sol = types.ModuleType("routes.solicitar_imagenes_automatico")
        stub_sol.search_scenes = lambda *a, **kw: []
        stub_sol.build_pairs = lambda *a, **kw: []
        sys.modules["routes.solicitar_imagenes_automatico"] = stub_sol

    return importlib.import_module("tasks.automated_pipeline")


class TestLocalInSARBridge(unittest.TestCase):
    def test_mark_main_busy_lifecycle_and_exception(self):
        from utils import local_insar_bridge as bridge

        fake_r = FakeRedis()
        with patch.object(bridge, "_get_redis", return_value=fake_r):
            with bridge.mark_main_busy("mintpy:test_volcano", ttl_seconds=120):
                keys = [k for k in fake_r.kv if k.startswith(bridge.MAIN_BUSY_PREFIX)]
                self.assertEqual(len(keys), 1)
                meta = json.loads(fake_r.kv[keys[0]])
                self.assertEqual(meta["label"], "mintpy:test_volcano")

            self.assertEqual(
                [k for k in fake_r.kv if k.startswith(bridge.MAIN_BUSY_PREFIX)], []
            )

            with self.assertRaises(RuntimeError):
                with bridge.mark_main_busy("mintpy:boom", ttl_seconds=120):
                    self.assertEqual(
                        len([k for k in fake_r.kv if k.startswith(bridge.MAIN_BUSY_PREFIX)]),
                        1,
                    )
                    raise RuntimeError("simulated error")

            self.assertEqual(
                [k for k in fake_r.kv if k.startswith(bridge.MAIN_BUSY_PREFIX)], []
            )

    def test_enqueue_local_insar_pairs_dedup_and_disk_skip(self):
        import tempfile
        from utils import local_insar_bridge as bridge

        fake_r = FakeRedis()
        g1 = "S1A_IW_SLC__1SDV_20260108T114631_20260108T114655_062675_07DBAF_4AB2"
        g2 = "S1A_IW_SLC__1SDV_20260201T114630_20260201T114653_063025_07E8AD_9E9C"
        g3 = "S1A_IW_SLC__1SDV_20260213T114629_20260213T114652_063200_07EF01_1111"

        with tempfile.TemporaryDirectory() as tmpdir:
            shared_dir = Path(tmpdir)
            (shared_dir / "S1AA_20260108T114631_20260201T114630_VVP024_INT80_G_ueF_043C.zip").write_bytes(b"PK")

            with patch.object(bridge, "_get_redis", return_value=fake_r), \
                 patch.object(bridge, "get_shared_dir", return_value=shared_dir), \
                 patch.object(bridge, "get_existing_pair_keys", return_value={"20260108T114631_20260201T114630"}):
                job_ids = bridge.enqueue_local_insar_pairs(
                    [(g1, g2), (g2, g3)], track=128, frame=547, year=2026
                )
                job_ids_2 = bridge.enqueue_local_insar_pairs(
                    [(g2, g3)], track=128, frame=547, year=2026
                )

        self.assertEqual(job_ids, ["local_128_547_2026_20260201T114630_20260213T114629"])
        self.assertEqual(job_ids_2, job_ids)
        self.assertIn(bridge.HYP3_EXHAUSTED_KEY, fake_r.kv)
        self.assertEqual(fake_r.llen(bridge.QUEUE_KEY), 1)
        payload = json.loads(fake_r.lists[bridge.QUEUE_KEY][0])
        self.assertEqual(payload["granule1"], g2)
        self.assertEqual(payload["granule2"], g3)
        self.assertEqual(payload["looks"], "20x4")
        self.assertEqual(len(payload["bbox"]), 4)

    def test_automated_pipeline_fallback_when_quota_exhausted(self):
        ap = _import_automated_pipeline()

        fake_r = FakeRedis()
        g1 = "S1A_IW_SLC__1SDV_20260201T114630_20260201T114653_063025_07E8AD_9E9C"
        g2 = "S1A_IW_SLC__1SDV_20260213T114629_20260213T114652_063200_07EF01_1111"

        with patch.object(ap, "_get_redis", return_value=fake_r), \
             patch("utils.local_insar_bridge._get_redis", return_value=fake_r), \
             patch.object(ap, "search_scenes", return_value=["s1", "s2"]), \
             patch.object(ap, "build_pairs", return_value=[(g1, g2)]), \
             patch.object(ap, "get_existing_pair_keys", return_value=set()), \
             patch.object(ap, "check_hyp3_quota", return_value=False), \
             patch.object(ap, "is_local_insar_enabled", return_value=True), \
             patch.object(ap, "enqueue_local_insar_pairs", return_value=["local_128_547_2026_20260201T114630_20260213T114629"]) as mock_enq:
            res = ap.pipeline_submit_hyp3.run(
                128, 547, 2026, "2026-02-01T00:00:00Z", "2026-02-28T23:59:59Z"
            )

        mock_enq.assert_called_once()
        self.assertEqual(res["job_ids"], [])
        self.assertEqual(res["local_job_ids"], ["local_128_547_2026_20260201T114630_20260213T114629"])
        self.assertEqual(res["source"], "local_insar")

    def test_automated_pipeline_keeps_hyp3_when_quota_ok(self):
        ap = _import_automated_pipeline()

        fake_r = FakeRedis()
        g1 = "S1A_IW_SLC__1SDV_20260201T114630_20260201T114653_063025_07E8AD_9E9C"
        g2 = "S1A_IW_SLC__1SDV_20260213T114629_20260213T114652_063200_07EF01_1111"

        with patch.object(ap, "_get_redis", return_value=fake_r), \
             patch.object(ap, "search_scenes", return_value=["s1", "s2"]), \
             patch.object(ap, "build_pairs", return_value=[(g1, g2)]), \
             patch.object(ap, "get_existing_pair_keys", return_value=set()), \
             patch.object(ap, "check_hyp3_quota", return_value=True), \
             patch.object(ap, "submit_insar_jobs", return_value=[{"job_id": "hyp3-1", "granule1": g1, "granule2": g2}]):
            res = ap.pipeline_submit_hyp3.run(
                128, 547, 2026, "2026-02-01T00:00:00Z", "2026-02-28T23:59:59Z"
            )

        self.assertEqual(res["job_ids"], ["hyp3-1"])
        self.assertEqual(res["local_job_ids"], [])

    def test_pipeline_wait_and_download_completes_on_local_jobs(self):
        import tempfile
        ap = _import_automated_pipeline()

        fake_r = FakeRedis()
        ljid = "local_128_547_2026_20260201T114630_20260213T114629"
        fake_r.set(
            f"geodesk:local_insar:job:{ljid}",
            json.dumps({
                "job_id": ljid,
                "status": "succeeded",
                "pair_key": "20260201T114630_20260213T114629",
            }),
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            shared_dir = Path(tmpdir)
            with patch.object(ap, "_get_redis", return_value=fake_r), \
                 patch("utils.local_insar_bridge._get_redis", return_value=fake_r), \
                 patch.object(ap, "get_shared_dir", return_value=shared_dir), \
                 patch.object(ap, "get_existing_pair_keys", return_value={"20260201T114630_20260213T114629"}):
                out = ap.pipeline_wait_and_download.run({
                    "job_ids": [],
                    "local_job_ids": [ljid],
                    "track": 128,
                    "frame": 547,
                    "year": 2026,
                    "lock_task_id": "task-123",
                })

        self.assertEqual(out["shared_dir"], str(shared_dir))


if __name__ == "__main__":
    unittest.main()
