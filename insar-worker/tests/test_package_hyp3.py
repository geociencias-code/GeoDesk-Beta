import math
import re
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from package_hyp3 import (
    SENTINEL1_WAVELENGTH_M,
    build_product_name,
    package_isce2_to_hyp3_zip,
)
from run_isce2_pair import extract_isce2_metadata, locate_dem_file

MINTPY_GAMMA_RE = re.compile(
    r"^S1[ABCD]{2}(_\d{8}T\d{6}){2}_(VV|HH)[PRO]\d{3}_INT\d{2}_G_[uw][ec][123F]_[0-9A-F]{4}$"
)
SHARED_PAIR_RE = re.compile(r"S1[ABCD]+_(\d{8}T\d{6})_(\d{8}T\d{6})_")


class TestPackageHyp3(unittest.TestCase):
    def test_product_name_compatible_with_mintpy_and_shared_storage(self):
        g1 = "S1A_IW_SLC__1SDV_20260108T114631_20260108T114655_062675_07DBAF_4AB2"
        g2 = "S1A_IW_SLC__1SDV_20260201T114630_20260201T114653_063025_07E8AD_9E9C"
        name = build_product_name(g1, g2, orbit_char="P", pixel_spacing=80)
        self.assertRegex(name, MINTPY_GAMMA_RE)
        m = SHARED_PAIR_RE.search(f"{name}.zip")
        self.assertIsNotNone(m)
        self.assertEqual(f"{m.group(1)}_{m.group(2)}", "20260108T114631_20260201T114630")

    def test_package_isce2_outputs_and_grid_snapping(self):
        g1 = "S1A_IW_SLC__1SDV_20260201T114630_20260201T114653_063025_07E8AD_9E9C"
        g2 = "S1A_IW_SLC__1SDV_20260213T114629_20260213T114652_063200_07EF01_1111"
        bbox = [13.60, -89.40, 13.85, -89.10]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            isce_dir = tmp_path / "merged"
            isce_dir.mkdir()
            out_dir = tmp_path / "shared"
            out_dir.mkdir()

            # 1. Create a synthetic reference HyP3 ZIP in out_dir with EPSG:32616, 80m, offset=40.0
            ref_name = "S1AA_20260108T114631_20260201T114630_VVP024_INT80_G_ueF_043C"
            ref_tif = tmp_path / f"{ref_name}_unw_phase.tif"
            ref_transform = from_origin(138440.0, 1611800.0, 80.0, 80.0)
            with rasterio.open(
                str(ref_tif),
                "w",
                driver="GTiff",
                height=10,
                width=10,
                count=1,
                dtype="float32",
                crs="EPSG:32616",
                transform=ref_transform,
                nodata=0.0,
            ) as dst:
                dst.write(np.ones((10, 10), dtype=np.float32), 1)
            with zipfile.ZipFile(out_dir / f"{ref_name}.zip", "w") as zf:
                zf.write(ref_tif, arcname=f"{ref_name}/{ref_tif.name}")

            # 2. Create synthetic ISCE2 geocoded rasters in EPSG:4326 covering bbox
            h, w = 80, 80
            geo_transform = from_origin(-89.50, 13.95, 0.005, 0.005)
            profile_1 = {
                "driver": "GTiff",
                "height": h,
                "width": w,
                "count": 1,
                "dtype": "float32",
                "crs": "EPSG:4326",
                "transform": geo_transform,
            }
            profile_2 = {**profile_1, "count": 2}

            unw_path = isce_dir / "filt_topophase.unw.geo"
            with rasterio.open(str(unw_path), "w", **profile_2) as dst:
                dst.write(np.full((h, w), 100.0, dtype=np.float32), 1)  # amplitude
                dst.write(np.full((h, w), 2.5, dtype=np.float32), 2)    # unw phase

            cor_path = isce_dir / "phsig.cor.geo"
            with rasterio.open(str(cor_path), "w", **profile_1) as dst:
                corr_arr = np.full((h, w), 0.85, dtype=np.float32)
                dst.write(corr_arr, 1)

            los_path = isce_dir / "los.rdr.geo"
            with rasterio.open(str(los_path), "w", **profile_2) as dst:
                dst.write(np.full((h, w), 39.0, dtype=np.float32), 1)     # inc deg
                dst.write(np.full((h, w), -101.0, dtype=np.float32), 2)   # az deg CCW from N

            dem_path = isce_dir / "z.rdr.geo"
            with rasterio.open(str(dem_path), "w", **profile_1) as dst:
                dst.write(np.full((h, w), 650.0, dtype=np.float32), 1)

            # 3. Package via package_isce2_to_hyp3_zip
            out_zip = package_isce2_to_hyp3_zip(
                unw_geo_path=unw_path,
                cor_geo_path=cor_path,
                los_geo_path=los_path,
                dem_geo_path=dem_path,
                granule1=g1,
                granule2=g2,
                output_dir=out_dir,
                bbox=bbox,
                isce_meta={"baseline": 45.2, "heading": 192.1},
                orbit_char="P",
            )

            self.assertTrue(out_zip.exists())
            prod_name = out_zip.stem
            self.assertRegex(prod_name, MINTPY_GAMMA_RE)

            with zipfile.ZipFile(out_zip, "r") as zf:
                txt_content = zf.read(f"{prod_name}/{prod_name}.txt").decode("utf-8")

            # Verify every line parses via MintPy's prep_hyp3 exact parser
            parsed = {}
            for line in txt_content.splitlines():
                key, value = line.strip().replace(" ", "").split(":")[:2]
                parsed[key] = value
            for req_key in (
                "ReferenceGranule",
                "ReferenceOrbitNumber",
                "Baseline",
                "UTCtime",
                "Heading",
                "Spacecraftheight",
                "Earthradiusatnadir",
                "Slantrangenear",
                "Rangelooks",
                "Azimuthlooks",
                "Unwrappingtype",
            ):
                self.assertIn(req_key, parsed)

            # Verify CRS, resolution, origin offset snapping, and angle/disp formulas
            with rasterio.open(f"/vsizip/{out_zip}/{prod_name}/{prod_name}_lv_theta.tif") as src:
                self.assertEqual(src.crs.to_epsg(), 32616)
                self.assertAlmostEqual(abs(src.transform.a), 80.0)
                self.assertAlmostEqual(src.bounds.left % 80.0, 40.0)
                self.assertAlmostEqual(src.bounds.bottom % 80.0, 40.0)
                theta = src.read(1)
                valid_theta = theta[theta != 0.0]
                inc_roundtrip = 90.0 - np.rad2deg(valid_theta)
                self.assertTrue(np.allclose(inc_roundtrip, 39.0, atol=1e-3))

            with rasterio.open(f"/vsizip/{out_zip}/{prod_name}/{prod_name}_lv_phi.tif") as src:
                phi = src.read(1)
                valid_phi = phi[phi != 0.0]
                az_roundtrip = np.rad2deg(valid_phi) - 90.0
                self.assertTrue(np.allclose(az_roundtrip, -101.0, atol=1e-3))

            # Inject a spatially varying unw phase to test los_disp & vert_disp sign/magnitude
            with rasterio.open(str(unw_path), "w", **profile_2) as dst:
                dst.write(np.full((h, w), 100.0, dtype=np.float32), 1)
                grad = np.tile(np.linspace(0.0, 4.0, w, dtype=np.float32), (h, 1))
                dst.write(grad, 2)

            out_zip2 = package_isce2_to_hyp3_zip(
                unw_geo_path=unw_path,
                cor_geo_path=cor_path,
                los_geo_path=los_path,
                dem_geo_path=dem_path,
                granule1=g1,
                granule2=g2,
                output_dir=out_dir,
                bbox=bbox,
            )
            with rasterio.open(f"/vsizip/{out_zip2}/{prod_name}/{prod_name}_unw_phase.tif") as u_src, \
                 rasterio.open(f"/vsizip/{out_zip2}/{prod_name}/{prod_name}_los_disp.tif") as l_src, \
                 rasterio.open(f"/vsizip/{out_zip2}/{prod_name}/{prod_name}_vert_disp.tif") as v_src, \
                 rasterio.open(f"/vsizip/{out_zip2}/{prod_name}/{prod_name}_lv_theta.tif") as t_src:
                u = u_src.read(1)
                l = l_src.read(1)
                v = v_src.read(1)
                t = t_src.read(1)
                mask = (u != 0.0) & (t != 0.0)
                self.assertTrue(np.any(mask))
                expected_los = -u[mask] * (SENTINEL1_WAVELENGTH_M / (4.0 * math.pi))
                self.assertTrue(np.allclose(l[mask], expected_los, atol=1e-6))
                expected_vert = expected_los / np.sin(t[mask])
                self.assertTrue(np.allclose(v[mask], expected_vert, atol=1e-6))

    def test_build_product_name_rounds_subday_12_day_repeat(self):
        name = build_product_name(
            "S1A_IW_SLC__1SDV_20260201T114630_20260201T114657_063022_07E8FE_1234",
            "S1A_IW_SLC__1SDV_20260213T114629_20260213T114656_063197_07EEFE_5678",
        )
        self.assertIn("_VVP012_", name)

    def test_locate_dem_file_prefers_cached_tif_over_dem_crop_vrt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            merged_dir = root / "merged"
            merged_dir.mkdir()
            vrt = merged_dir / "dem.crop.vrt"
            vrt.write_text("<VRTDataset/>", encoding="utf-8")
            cached_tif = root / "glo30.tif"
            cached_tif.write_bytes(b"tif")
            dem_wgs84 = root / "demLat.dem.wgs84"
            dem_wgs84.write_bytes(b"wgs84")

            resolved = locate_dem_file(merged_dir, cached_tif, dem_wgs84)
            self.assertEqual(resolved, cached_tif)

    def test_extract_isce2_metadata_averages_topsapp_bperp_substrings(self):
        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp)
            tops_proc = work_dir / "topsProc.xml"
            tops_proc.write_text(
                """<topsProc>
  <component name="baseline">
    <property name="IW-1 Bperp at midrange for first common burst">
      <value>-200.14</value>
    </property>
    <property name="IW-2 Bperp at midrange for last common burst">
      <value>-200.34</value>
    </property>
  </component>
</topsProc>
""",
                encoding="utf-8",
            )
            meta = extract_isce2_metadata(work_dir)
            self.assertIn("baseline", meta)
            self.assertAlmostEqual(meta["baseline"], -200.24, places=6)

    def test_build_product_name_supports_s1d_and_cross_platform_s1ad(self):
        s1a = "S1A_IW_SLC__1SDV_20260508T114628_20260508T114652_064425_081D1A_DFF7"
        s1d1 = "S1D_IW_SLC__1SDV_20260819T114548_20260819T114611_004194_007AF7_8C5D"
        s1d2 = "S1D_IW_SLC__1SDV_20260831T114549_20260831T114612_004369_008126_66E1"

        cross_name = build_product_name(s1a, s1d1)
        self.assertTrue(cross_name.startswith("S1AD_20260508T114628_20260819T114548_VVP103_"))
        self.assertRegex(cross_name, MINTPY_GAMMA_RE)
        self.assertRegex(f"{cross_name}.zip", SHARED_PAIR_RE)

        s1dd_name = build_product_name(s1d1, s1d2)
        self.assertTrue(s1dd_name.startswith("S1DD_20260819T114548_20260831T114549_VVP012_"))
        self.assertRegex(s1dd_name, MINTPY_GAMMA_RE)
        self.assertRegex(f"{s1dd_name}.zip", SHARED_PAIR_RE)


if __name__ == "__main__":
    unittest.main()
