import importlib
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _ensure_stub_deps():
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


def _import_real_modules():
    _ensure_stub_deps()
    sol = importlib.import_module("routes.solicitar_imagenes_automatico")
    orch = importlib.import_module("tasks.orchestrator")
    return sol, orch


def _fake_scene(granule: str, start_time: str, platform: str | None = None):
    props = {"sceneName": granule, "startTime": start_time}
    if platform is not None:
        props["platform"] = platform
    return SimpleNamespace(properties=props)


class TestSentinel1DPipeline(unittest.TestCase):
    def test_shared_storage_extract_pair_key_supports_s1c_and_s1d(self):
        from utils.shared_storage import extract_pair_key

        self.assertEqual(
            extract_pair_key("S1DD_20260819T114548_20260831T114549_VVP012_INT80_G_ueF_ABCD.zip"),
            "20260819T114548_20260831T114549",
        )
        self.assertEqual(
            extract_pair_key("S1AD_20260508T114628_20260819T114548_VVP103_INT80_G_ueF_1234.zip"),
            "20260508T114628_20260819T114548",
        )
        self.assertEqual(
            extract_pair_key("S1CD_20260601T114548_20260613T114549_VVP012_INT80_G_ueF_5678.zip"),
            "20260601T114548_20260613T114549",
        )

    def test_get_platform_and_build_pairs_connects_s1a_and_s1d(self):
        sol, _ = _import_real_modules()

        s1a_apr = _fake_scene(
            "S1A_IW_SLC__1SDV_20260426T114629_20260426T114652_064250_0816A2_6E90",
            "2026-04-26T11:46:29Z",
            "Sentinel-1A",
        )
        s1a_may = _fake_scene(
            "S1A_IW_SLC__1SDV_20260508T114628_20260508T114652_064425_081D1A_DFF7",
            "2026-05-08T11:46:28Z",
            "Sentinel-1A",
        )
        s1d_aug1 = _fake_scene(
            "S1D_IW_SLC__1SDV_20260819T114548_20260819T114611_004194_007AF7_8C5D",
            "2026-08-19T11:45:48Z",
            "Sentinel-1D",
        )
        s1d_aug2 = _fake_scene(
            "S1D_IW_SLC__1SDV_20260831T114549_20260831T114612_004369_008126_66E1",
            "2026-08-31T11:45:49Z",
            None,
        )
        s1c_sep = _fake_scene(
            "S1C_IW_SLC__1SDV_20260912T114549_20260912T114613_009999_00ABCD_1111",
            "2026-09-12T11:45:49Z",
            "Sentinel-1C",
        )

        self.assertEqual(sol.get_platform(s1a_apr), "S1A")
        self.assertEqual(sol.get_platform(s1d_aug1), "S1D")
        self.assertEqual(sol.get_platform(s1d_aug2), "S1D")
        self.assertEqual(sol.get_platform(s1c_sep), "S1C")

        pairs = sol.build_pairs([s1d_aug1, s1a_apr, s1d_aug2, s1a_may], day_interval=12)
        g_apr = s1a_apr.properties["sceneName"]
        g_may = s1a_may.properties["sceneName"]
        g_aug1 = s1d_aug1.properties["sceneName"]
        g_aug2 = s1d_aug2.properties["sceneName"]
        self.assertEqual(
            pairs,
            [
                (g_apr, g_may),
                (g_apr, g_aug1),
                (g_may, g_aug1),
                (g_may, g_aug2),
                (g_aug1, g_aug2),
            ],
        )

        # Constelación distinta (no Sentinel-1) sigue filtrándose
        non_s1 = _fake_scene("ALOS2_OTHER_SCENE", "2026-09-01T00:00:00Z", "ALOS")
        self.assertEqual(sol.build_pairs([s1d_aug1, non_s1], day_interval=12), [])

    def test_bootstrap_historical_triggers_incremental_update_on_current_year(self):
        _, orch = _import_real_modules()

        fake_now = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
        fake_dt = MagicMock(wraps=datetime)
        fake_dt.now.return_value = fake_now

        checked_missing_years = []

        def fake_missing(track, frame, year):
            checked_missing_years.append((track, frame, year))
            return [("g1_s1a", "g2_s1d")] if year == 2026 else []

        with patch.object(orch, "datetime", fake_dt), \
             patch.object(orch, "get_track_frame_groups", return_value={(128, 547): ["ilopango"]}), \
             patch.object(orch, "all_volcanoes_processed", return_value=True), \
             patch.object(orch, "previous_year_zips_cleared", return_value=True), \
             patch.object(orch, "_is_download_running", return_value=False), \
             patch.object(orch, "_find_missing_pairs_for_year", side_effect=fake_missing), \
             patch.object(orch, "_launch_download_for_group") as mock_launch:
            orch.bootstrap_historical.run()

        self.assertEqual(checked_missing_years, [(128, 547, 2026)])
        mock_launch.assert_called_once_with(
            128, 547, 2026, "2026-01-01T00:00:00Z", "2026-12-31T23:59:59Z"
        )

        # Cuando no faltan pares, no relanza descarga
        with patch.object(orch, "datetime", fake_dt), \
             patch.object(orch, "get_track_frame_groups", return_value={(128, 547): ["ilopango"]}), \
             patch.object(orch, "all_volcanoes_processed", return_value=True), \
             patch.object(orch, "previous_year_zips_cleared", return_value=True), \
             patch.object(orch, "_is_download_running", return_value=False), \
             patch.object(orch, "_find_missing_pairs_for_year", return_value=[]), \
             patch.object(orch, "_launch_download_for_group") as mock_launch_idle:
            orch.bootstrap_historical.run()

        mock_launch_idle.assert_not_called()

    def test_enqueue_volcano_processing_skips_when_no_new_zips_and_already_processed(self):
        _, orch = _import_real_modules()

        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp)
            (shared / "S1DD_20260819T114548_20260831T114549_VVP012_INT80_G_ueF_9ABC.zip").write_bytes(b"PK")

            with patch.object(orch, "get_shared_dir", return_value=shared), \
                 patch.object(orch, "all_volcanoes_processed", return_value=True), \
                 patch.object(orch, "chain") as mock_chain:
                orch._enqueue_volcano_processing.run(
                    {"track": 128, "frame": 547, "year": 2026, "skipped": True},
                    volcanoes=["ilopango"],
                )
                mock_chain.assert_not_called()

                orch._enqueue_volcano_processing.run(
                    {"track": 128, "frame": 547, "year": 2026, "downloaded_new": 0, "local_completed": 0},
                    volcanoes=["ilopango"],
                )
                mock_chain.assert_not_called()

                orch._enqueue_volcano_processing.run(
                    {"track": 128, "frame": 547, "year": 2026, "downloaded_new": 2, "local_completed": 0},
                    volcanoes=["ilopango", "santa_ana"],
                )
                self.assertEqual(mock_chain.call_count, 2)

    def test_monthly_cron_update_queries_full_year_up_to_last_month_end(self):
        _, orch = _import_real_modules()

        fake_dec = MagicMock(wraps=datetime)
        fake_dec.now.return_value = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)

        with patch.object(orch, "datetime", fake_dec), \
             patch.object(orch, "get_track_frame_groups", return_value={(128, 547): ["ilopango"]}), \
             patch.object(orch, "_launch_download_for_group") as mock_launch:
            orch.monthly_cron_update.run()

        mock_launch.assert_called_once_with(
            128, 547, 2026, "2026-01-01T00:00:00Z", "2026-11-30T23:59:59Z"
        )


if __name__ == "__main__":
    unittest.main()
