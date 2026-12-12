import importlib.util
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from utils.insar_analytics import (
    apply_projection,
    compute_pixel_velocities,
    compute_trend_change,
    extract_transect_profile,
    fit_linear_seasonal,
    stitch_yearly_cubes,
)


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


_FULL_STACK_AVAILABLE = all(_has_module(m) for m in ("pandas", "pyarrow", "fastapi", "h5py"))


class TestInsarAnalyticsMath(unittest.TestCase):
    """Pruebas unitarias NumPy puras del motor geodésico (sin dependencias externas)."""

    def test_stitch_yearly_cubes_accumulates_and_deduplicates(self):
        # 2 píxeles: (0,0) siempre válido; (0,1) con NaN en la última fecha del 2024
        cube_2024 = np.array([
            [[0.0, 0.0]],
            [[10.0, 8.0]],
            [[10.0, np.nan]],
        ], dtype=np.float32)
        dates_2024 = ["2024-01-05", "2024-12-15", "2024-12-27"]

        # 2025 repite frontera 2024-12-27 al inicio y acumula +15 mm extra
        cube_2025 = np.array([
            [[0.0, 0.0]],
            [[15.0, 15.0]],
        ], dtype=np.float32)
        dates_2025 = ["2024-12-27", "2025-12-20"]

        # 2026 arranca en 2 mm (offset local) y sube a 7 mm (+5 mm neto en 2026)
        cube_2026 = np.array([
            [[2.0, 2.0]],
            [[7.0, 7.0]],
        ], dtype=np.float32)
        dates_2026 = ["2026-01-10", "2026-12-05"]

        all_dates, stitched, boundaries = stitch_yearly_cubes([
            (2026, dates_2026, cube_2026),
            (2024, dates_2024, cube_2024),
            (2025, dates_2025, cube_2025),
        ])

        self.assertEqual(
            all_dates,
            ["2024-01-05", "2024-12-15", "2024-12-27", "2025-12-20", "2026-01-10", "2026-12-05"],
        )
        self.assertEqual(stitched.shape, (6, 1, 2))
        # Píxel (0,0): 0 -> 10 -> 10 -> 25 -> 25 -> 30 (acumulación += en 3 años)
        np.testing.assert_allclose(stitched[:, 0, 0], [0.0, 10.0, 10.0, 25.0, 25.0, 30.0], atol=1e-4)
        # Píxel (0,1) último finito 2024 es 8.0 (el NaN en 12-27 no borra el último finito previo)
        self.assertAlmostEqual(float(stitched[3, 0, 1]), 23.0, places=4)
        self.assertAlmostEqual(float(stitched[5, 0, 1]), 28.0, places=4)
        self.assertEqual([b["year"] for b in boundaries], [2024, 2025, 2026])

    def test_compute_pixel_velocities_recovers_exact_slopes(self):
        t_yr = np.linspace(0.0, 2.5, 26)
        disp = np.zeros((26, 1, 3), dtype=np.float32)
        disp[:, 0, 0] = 30.0 * t_yr + 1.0
        disp[:, 0, 1] = -20.0 * t_yr - 2.0
        disp[:, 0, 2] = 0.0

        res = compute_pixel_velocities(t_yr, disp)
        self.assertAlmostEqual(float(res["vel_mm_yr"][0, 0]), 30.0, places=3)
        self.assertAlmostEqual(float(res["vel_mm_yr"][0, 1]), -20.0, places=3)
        self.assertAlmostEqual(float(res["vel_mm_yr"][0, 2]), 0.0, places=3)
        self.assertAlmostEqual(float(res["r2"][0, 0]), 1.0, places=4)
        self.assertAlmostEqual(float(res["cum_mm"][0, 0]), 75.0, places=3)
        self.assertAlmostEqual(float(res["cum_mm"][0, 1]), -50.0, places=3)
        self.assertLess(float(res["vel_std_mm_yr"][0, 0]), 1e-3)

    def test_fit_linear_seasonal_and_anomaly_detection(self):
        t_yr = np.linspace(0.0, 3.0, 74)
        signal = (
            25.0 * t_yr
            + 8.0 * np.cos(2.0 * np.pi * t_yr)
            + 3.0 * np.sin(4.0 * np.pi * t_yr)
            - 2.0
        )
        # Inyectar un salto transitorio (> ±2σ) en época 40
        noisy = signal.copy()
        noisy[40] += 25.0

        fit = fit_linear_seasonal(t_yr, noisy)
        self.assertTrue(fit["has_seasonal_fit"])
        self.assertAlmostEqual(fit["velocity_mm_yr"], 25.0, delta=1.5)
        self.assertAlmostEqual(fit["annual_amplitude_mm"], 8.0, delta=1.5)
        self.assertAlmostEqual(fit["semiannual_amplitude_mm"], 3.0, delta=1.5)
        self.assertIn(40, fit["anomaly_indices"])

    def test_compute_trend_change_statuses(self):
        t_yr = np.linspace(0.0, 3.0, 60)

        # Aceleración reciente (+2 mm/yr histórico -> +28 mm/yr último año)
        y_accel = np.where(t_yr < 2.0, 2.0 * t_yr, 4.0 + 28.0 * (t_yr - 2.0))
        self.assertEqual(compute_trend_change(t_yr, y_accel)["status"], "aceleracion_reciente")

        # Tendencia sostenida (+8 mm/yr uniforme)
        y_sust = 8.0 * t_yr
        self.assertEqual(compute_trend_change(t_yr, y_sust)["status"], "tendencia_sostenida")

        # Estable (+1 mm/yr uniforme)
        y_stable = 1.0 * t_yr
        self.assertEqual(compute_trend_change(t_yr, y_stable)["status"], "estable")

    def test_apply_projection_vertical_and_fallback(self):
        los = np.array([[10.0, 10.0, 10.0]], dtype=np.float32)
        inc = np.array([[45.0, 30.0, np.nan]], dtype=np.float32)

        kept = apply_projection(los, "los", inc)
        np.testing.assert_allclose(kept, los)

        vert = apply_projection(los, "vertical", inc)
        self.assertAlmostEqual(float(vert[0, 0]), 10.0 / np.cos(np.deg2rad(45.0)), places=4)
        self.assertAlmostEqual(float(vert[0, 1]), 10.0 / np.cos(np.deg2rad(30.0)), places=4)
        self.assertAlmostEqual(float(vert[0, 2]), 10.0 / np.cos(np.deg2rad(39.0)), places=4)

    def test_extract_transect_profile_and_dem_correlation(self):
        lats = np.linspace(13.80, 13.90, 21)
        lons = np.linspace(-89.68, -89.58, 21)
        lon_2d, lat_2d = np.meshgrid(lons, lats)

        # Fuente cónica centrada en (13.85, -89.63) donde elevación y velocidad crecen juntas
        dist2 = (lat_2d - 13.85) ** 2 + (lon_2d + 89.63) ** 2
        height_2d = 2300.0 - dist2 * 300000.0
        vel_2d = 40.0 * np.exp(-dist2 / 0.0008)
        cum_2d = vel_2d * 2.5
        coh_2d = np.full_like(vel_2d, 0.85)

        prof_we = extract_transect_profile(
            lats=lats,
            lons=lons,
            vel_2d=vel_2d,
            cum_2d=cum_2d,
            height_2d=height_2d,
            coh_2d=coh_2d,
            start_lat=13.85,
            start_lon=-89.68,
            end_lat=13.85,
            end_lon=-89.58,
            center_lat=13.85,
            center_lon=-89.63,
            n_samples=41,
            signed_from_center=True,
        )
        self.assertTrue(prof_we["has_elevation"])
        self.assertIsNotNone(prof_we["elevation_velocity_corr"])
        self.assertGreater(prof_we["elevation_velocity_corr"], 0.85)
        dists = [s["distance_km"] for s in prof_we["samples"]]
        self.assertLess(dists[0], 0.0)
        self.assertGreater(dists[-1], 0.0)
        self.assertAlmostEqual(dists[20], 0.0, places=2)


@unittest.skipUnless(_FULL_STACK_AVAILABLE, "Requiere pandas, pyarrow, fastapi y h5py")
class TestInsarAnalyticsFullStack(unittest.TestCase):
    """Pruebas de integración sobre Parquet, HDF5 auxiliares Fase 2 y FastAPI /api/viz/*."""

    def setUp(self):
        import pandas as pd
        import h5py
        import utils.timeseries_parquet as tp
        import utils.insar_analytics as ia

        self.tp = tp
        self.ia = ia
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        self.pq_patcher = patch.object(tp, "PARQUET_DIR", self.tmp_path / "parquets")
        self.pq_patcher.start()
        ia.clear_analytics_cache()

        # Generar cubos sintéticos para santa_ana (2024, 2025, 2026) con fuente en cráter
        # y señal atmosférica común (+18 mm en la mitad del 2025) tanto en cráter como en B
        lats = np.linspace(13.80, 13.90, 15)
        lons = np.linspace(-89.68, -89.58, 15)
        lon_2d, lat_2d = np.meshgrid(lons, lats)

        c_lat, c_lon = 13.8533, -89.6300
        dist_deg2 = (lat_2d - c_lat) ** 2 + (lon_2d - c_lon) ** 2
        crater_rate = 30.0 * np.exp(-dist_deg2 / 0.00025)  # ~30 mm/yr en cráter, ~0 mm/yr en ref B

        for year, base_offset, n_ep in [(2024, 0.0, 10), (2025, 0.0, 10), (2026, 0.0, 8)]:
            t0 = datetime(year, 1, 10, tzinfo=timezone.utc)
            rows = []
            for ti in range(n_ep):
                dt = t0 + timedelta(days=ti * 32)
                t_yr_local = ti * 32.0 / 365.25
                atm = 18.0 if (year == 2025 and ti == 4) else 0.0
                vals = base_offset + crater_rate * t_yr_local + atm
                for r in range(len(lats)):
                    for c in range(len(lons)):
                        rows.append({
                            "lat": round(float(lats[r]), 6),
                            "lon": round(float(lons[c]), 6),
                            "date": dt,
                            "deformation": round(float(vals[r, c]), 4),
                            "volcano": "santa_ana",
                            "year": year,
                        })
            tp.save_timeseries(pd.DataFrame(rows), "santa_ana", year, overwrite=True)

        # Guardar archivos MintPy sintéticos Fase 2 y extraer aux_santa_ana.parquet
        work_dir = self.tmp_path / "mintpy_work"
        (work_dir / "inputs").mkdir(parents=True, exist_ok=True)
        H, W = len(lats), len(lons)
        height_2d = (2300.0 - dist_deg2 * 250000.0).astype(np.float32)
        inc_2d = np.full((H, W), 38.5, dtype=np.float32)
        coh_2d = np.where(dist_deg2 < 0.0006, 0.82, 0.40).astype(np.float32)

        with h5py.File(work_dir / "inputs" / "geometryGeo.h5", "w") as gf:
            gf.create_dataset("height", data=height_2d)
            gf.create_dataset("incidenceAngle", data=inc_2d)
            gf.create_dataset("latitude", data=lat_2d)
            gf.create_dataset("longitude", data=lon_2d)
        with h5py.File(work_dir / "temporalCoherence.h5", "w") as cf:
            cf.create_dataset("temporalCoherence", data=coh_2d)

        aux_path = tp.save_aux_layers_from_mintpy(
            work_dir, "santa_ana", 13.80, 13.90, -89.68, -89.58
        )
        self.assertIsNotNone(aux_path)
        self.assertTrue(aux_path.exists())

    def tearDown(self):
        self.ia.clear_analytics_cache()
        self.pq_patcher.stop()
        self.tmpdir.cleanup()

    def test_concatenate_timeseries_accumulates_offset(self):
        df = self.tp.concatenate_timeseries("santa_ana", [2024, 2025, 2026])
        self.assertEqual(sorted(df["year"].unique().tolist()), [2024, 2025, 2026])
        self.assertGreater(len(df), 0)

    def test_grid_timeseries_differential_transect_and_exports(self):
        overview = self.ia.build_overview(projection="los")
        sa_card = next(v for v in overview["volcanoes"] if v["id"] == "santa_ana")
        self.assertTrue(sa_card["has_data"])
        self.assertEqual(sa_card["years_available"], [2024, 2025, 2026])
        self.assertTrue(sa_card["height_available"])
        self.assertTrue(sa_card["coherence_available"])
        json.dumps(overview, allow_nan=False)

        # Máscara de coherencia >= 0.6 debe filtrar el anillo exterior (coh=0.40)
        grid_all = self.ia.build_grid("santa_ana", min_coherence=0.0)
        grid_coh = self.ia.build_grid("santa_ana", min_coherence=0.6)
        self.assertEqual(grid_coh["meta"]["years_available"], [2024, 2025, 2026])
        self.assertGreater(grid_all["valid_pixels"], grid_coh["valid_pixels"])
        self.assertIsNotNone(grid_coh["height_m"])
        json.dumps(grid_coh, allow_nan=False)

        # Diferencial A (cráter) - B (periferia) cancela el pico atmosférico de +18 mm
        ts_raw = self.ia.build_timeseries("santa_ana", mode="crater")
        ts_diff = self.ia.build_timeseries(
            "santa_ana",
            mode="crater",
            ref_lat=13.812,
            ref_lon=-89.668,
            ref_radius_m=900.0,
        )
        raw_res_max = max(abs(p["residual"]) for p in ts_raw["series"] if p["residual"] is not None)
        diff_res_max = max(abs(p["residual"]) for p in ts_diff["series"] if p["residual"] is not None)
        self.assertGreater(raw_res_max, 8.0)
        self.assertLess(diff_res_max, 2.0)

        # Transecta con correlación DEM Fase 2
        tr = self.ia.build_transect("santa_ana", orientation="we")
        self.assertTrue(tr["has_elevation"])
        self.assertIsNotNone(tr["elevation_velocity_corr"])
        self.assertGreater(tr["elevation_velocity_corr"], 0.7)

        # Comparativa + Exportaciones CSV / GeoJSON
        comp = self.ia.build_comparison(["santa_ana"], mode="crater")
        self.assertEqual(comp["volcanoes"], ["santa_ana"])

        fname_csv, csv_text = self.ia.build_export_csv("santa_ana", mode="crater")
        self.assertTrue(fname_csv.endswith(".csv"))
        self.assertIn("date,t_yr,deformation_mm", csv_text)

        fname_geo, geojson = self.ia.build_export_geojson("santa_ana")
        self.assertTrue(fname_geo.endswith(".geojson"))
        self.assertEqual(geojson["type"], "FeatureCollection")
        self.assertGreater(len(geojson["features"]), 0)

    def test_visualization_routes_validation_and_responses(self):
        from fastapi import HTTPException
        from routes.visualization import (
            export_volcano_data,
            get_observatory_overview,
            get_volcano_comparison,
            get_volcano_grid,
            get_volcano_timeseries_decomposed,
            get_volcano_transect,
            get_volcanoes,
            router,
        )

        route_paths = {r.path for r in router.routes}
        for expected_path in (
            "/api/viz/overview",
            "/api/viz/volcanoes/{volcano}/grid",
            "/api/viz/volcanoes/{volcano}/timeseries",
            "/api/viz/volcanoes/{volcano}/transect",
            "/api/viz/compare",
            "/api/viz/volcanoes/{volcano}/export",
        ):
            self.assertIn(expected_path, route_paths)

        with self.assertRaises(HTTPException) as ctx404:
            get_volcano_grid("desconocido", metric="velocity", period="all", projection="los", min_coherence=0.0)
        self.assertEqual(ctx404.exception.status_code, 404)

        with self.assertRaises(HTTPException) as ctx400_proj:
            get_volcano_grid("santa_ana", metric="velocity", period="all", projection="diagonal", min_coherence=0.0)
        self.assertEqual(ctx400_proj.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx400_coh:
            get_volcano_grid("santa_ana", metric="velocity", period="all", projection="los", min_coherence=0.99)
        self.assertEqual(ctx400_coh.exception.status_code, 400)

        ov = get_observatory_overview(projection="vertical", min_coherence=0.0)
        json.dumps(ov, allow_nan=False)

        gr = get_volcano_grid("santa_ana", metric="cumulative", period="2026", projection="los", min_coherence=0.5)
        json.dumps(gr, allow_nan=False)

        ts_resp = get_volcano_timeseries_decomposed(
            "santa_ana",
            mode="crater",
            lat=None,
            lon=None,
            radius_m=None,
            ref_lat=None,
            ref_lon=None,
            ref_radius_m=None,
            period="all",
            projection="los",
            min_coherence=0.0,
        )
        json.dumps(ts_resp, allow_nan=False)

        tr_resp = get_volcano_transect(
            "santa_ana",
            orientation="ns",
            start_lat=None,
            start_lon=None,
            end_lat=None,
            end_lon=None,
            period="all",
            projection="los",
            min_coherence=0.0,
        )
        json.dumps(tr_resp, allow_nan=False)

        cmp_resp = get_volcano_comparison(
            volcanoes="santa_ana",
            mode="crater",
            projection="los",
            min_coherence=0.0,
        )
        json.dumps(cmp_resp, allow_nan=False)

        vlist = get_volcanoes()
        self.assertTrue(any(v["id"] == "santa_ana" and "summit_elevation_m" in v for v in vlist["volcanoes"]))

        csv_http = export_volcano_data(
            "santa_ana",
            format="csv",
            mode="crater",
            lat=None,
            lon=None,
            radius_m=None,
            ref_lat=None,
            ref_lon=None,
            ref_radius_m=None,
            period="all",
            projection="los",
            min_coherence=0.0,
        )
        self.assertIn("text/csv", csv_http.media_type)
        self.assertIn('filename="', csv_http.headers["content-disposition"])

        geo_http = export_volcano_data(
            "santa_ana",
            format="geojson",
            mode="crater",
            lat=None,
            lon=None,
            radius_m=None,
            ref_lat=None,
            ref_lon=None,
            ref_radius_m=None,
            period="all",
            projection="los",
            min_coherence=0.0,
        )
        self.assertIn("application/geo+json", geo_http.media_type)


if __name__ == "__main__":
    unittest.main()
