#!/usr/bin/env python3
"""
run_isce2_pair.py
-----------------
Ejecuta el flujo completo de interferometría Sentinel-1 TOPSAR usando ISCE2
(`topsApp.py`) + SNAPHU + DEM Copernicus GLO-30 + órbitas precisas/restituidas
(`sentineleof`) y empaqueta el resultado en formato HyP3 con `package_hyp3.py`.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from package_hyp3 import package_isce2_to_hyp3_zip


def emit_stage(stage: str, progress: int) -> None:
    print(f"STAGE:{stage}:{progress}", flush=True)


def parse_bbox(raw: str) -> List[float]:
    parts = [float(x.strip()) for x in raw.split(",")]
    if len(parts) != 4:
        raise ValueError(f"Bbox inválido '{raw}', esperado lat_min,lon_min,lat_max,lon_max")
    lat_min, lon_min, lat_max, lon_max = parts
    return [
        min(lat_min, lat_max),
        min(lon_min, lon_max),
        max(lat_min, lat_max),
        max(lon_min, lon_max),
    ]


def parse_looks(raw: str) -> Tuple[int, int]:
    parts = raw.lower().split("x")
    if len(parts) != 2:
        raise ValueError(f"Formato de looks inválido '{raw}', esperado '20x4'")
    return int(parts[0]), int(parts[1])


def download_orbits(slc1_path: Path, slc2_path: Path, orbit_dir: Path) -> str:
    """Descarga órbitas POEORB/RESORB vía `sentineleof` y retorna 'P' o 'R'."""
    from eof.download import download_eofs

    orbit_dir.mkdir(parents=True, exist_ok=True)
    slc_dates = []
    missions = []
    for p in (slc1_path, slc2_path):
        # eof.download.download_eofs acepta rutas o nombres de escena
        stem = p.name.replace(".zip", "")
        missions.append(stem[:3])
        import re
        m = re.search(r"_(\d{8}T\d{6})_", stem)
        if m:
            from datetime import datetime
            slc_dates.append(datetime.strptime(m.group(1), "%Y%m%dT%H%M%S"))

    downloaded = download_eofs(
        orbit_dts=slc_dates,
        missions=missions,
        save_dir=str(orbit_dir),
    )
    used_files = [Path(f).name for f in (downloaded or [])]
    if used_files and all("POEORB" in n for n in used_files):
        return "P"
    if any("RESORB" in n for n in used_files):
        return "R"
    # Revisar si ya existían en cache
    poeorb = list(orbit_dir.glob("*POEORB*.EOF"))
    return "P" if poeorb else "R"


def prepare_dem(bbox: List[float], dem_dir: Path, work_dir: Path) -> Tuple[Path, Path]:
    """Descarga y ensambla Copernicus GLO-30 con `dem-stitcher`, generando el
    archivo `.dem.wgs84` + `.xml` + `.vrt` requerido por ISCE2 `topsApp.py`.
    Retorna `(dem_wgs84, cached_tif)`.
    """
    from dem_stitcher import stitch_dem
    import rasterio

    dem_dir.mkdir(parents=True, exist_ok=True)
    # Margen de 0.50° alrededor del AOI para corregistro y geocodificación ISCE2
    lat_min, lon_min, lat_max, lon_max = bbox
    bounds = [
        round(lon_min - 0.50, 2),
        round(lat_min - 0.50, 2),
        round(lon_max + 0.50, 2),
        round(lat_max + 0.50, 2),
    ]
    key = f"glo30_{bounds[0]}_{bounds[1]}_{bounds[2]}_{bounds[3]}".replace("-", "m").replace(".", "p")
    cached_tif = dem_dir / f"{key}.tif"

    if not cached_tif.exists():
        X, p = stitch_dem(
            bounds,
            dem_name="glo_30",
            dst_ellipsoidal_height=True,
            dst_area_or_point="Point",
        )
        with rasterio.open(str(cached_tif), "w", **p) as ds:
            ds.write(X, 1)

    dem_wgs84 = work_dir / "dem.wgs84"
    # Convertir GeoTIFF a formato binario ISCE/ENVI Float32 + XML/VRT
    subprocess.run(
        [
            "gdal_translate",
            "-of", "ISCE",
            "-ot", "Float32",
            str(cached_tif),
            str(dem_wgs84),
        ],
        check=True,
    )
    # Generar XML compatible con ISCE2
    fix_script = None
    isce_home = os.environ.get("ISCE_HOME", "")
    for candidate in (
        Path(isce_home) / "applications" / "gdal2isce_xml.py",
        Path(isce_home) / "applications" / "fixImageXml.py",
    ):
        if candidate.exists():
            fix_script = candidate
            break

    if fix_script and fix_script.name == "gdal2isce_xml.py":
        subprocess.run([sys.executable, str(fix_script), "-i", str(dem_wgs84)], check=True)
    else:
        subprocess.run(["gdal2isce_xml.py", "-i", str(dem_wgs84)], check=False)

    if not (work_dir / "dem.wgs84.xml").exists():
        raise RuntimeError(f"No se generó {work_dir / 'dem.wgs84.xml'} para ISCE2")

    return dem_wgs84, cached_tif


def detect_swaths_for_bbox(slc_zip: Path, bbox: List[float]) -> List[int]:
    """Determina qué sub-swaths (1, 2, 3) de un Sentinel-1 IW SLC intersectan `bbox`."""
    lat_min, lon_min, lat_max, lon_max = bbox
    intersecting: List[int] = []

    with zipfile.ZipFile(slc_zip, "r") as zf:
        ann_files = [
            n for n in zf.namelist()
            if "/annotation/s1" in n and n.endswith(".xml") and "-vv-" in n
        ]
        for swath_idx in (1, 2, 3):
            token = f"-iw{swath_idx}-"
            matches = [n for n in ann_files if token in n]
            if not matches:
                continue
            xml_bytes = zf.read(matches[0])
            root = ET.fromstring(xml_bytes)
            lats = [float(el.text) for el in root.findall(".//geolocationGridPoint/latitude") if el.text]
            lons = [float(el.text) for el in root.findall(".//geolocationGridPoint/longitude") if el.text]
            if not lats or not lons:
                continue
            s_lat_min, s_lat_max = min(lats), max(lats)
            s_lon_min, s_lon_max = min(lons), max(lons)
            overlaps = (
                s_lat_max >= lat_min
                and s_lat_min <= lat_max
                and s_lon_max >= lon_min
                and s_lon_min <= lon_max
            )
            if overlaps:
                intersecting.append(swath_idx)

    return intersecting or [1, 2, 3]


def write_topsapp_xmls(
    work_dir: Path,
    slc1_path: Path,
    slc2_path: Path,
    orbit_dir: Path,
    dem_wgs84: Path,
    swaths: List[int],
    bbox: List[float],
    range_looks: int,
    azimuth_looks: int,
) -> Path:
    """Genera `reference.xml`, `secondary.xml` y `topsApp.xml` en `work_dir`."""
    lat_min, lon_min, lat_max, lon_max = bbox
    roi = [lat_min, lat_max, lon_min, lon_max]

    (work_dir / "reference.xml").write_text(
        f"""<component name="reference">
  <property name="safe">['{slc1_path}']</property>
  <property name="output directory">reference</property>
  <property name="orbit directory">{orbit_dir}</property>
  <property name="auxiliary data directory">{orbit_dir}</property>
  <property name="polarization">vv</property>
  <property name="region of interest">{roi}</property>
</component>
""",
        encoding="utf-8",
    )

    (work_dir / "secondary.xml").write_text(
        f"""<component name="secondary">
  <property name="safe">['{slc2_path}']</property>
  <property name="output directory">secondary</property>
  <property name="orbit directory">{orbit_dir}</property>
  <property name="auxiliary data directory">{orbit_dir}</property>
  <property name="polarization">vv</property>
  <property name="region of interest">{roi}</property>
</component>
""",
        encoding="utf-8",
    )

    topsapp_xml = work_dir / "topsApp.xml"
    topsapp_xml.write_text(
        f"""<topsApp>
  <component name="topsinsar">
    <property name="sensor name">SENTINEL1</property>
    <property name="swaths">{swaths}</property>
    <property name="range looks">{range_looks}</property>
    <property name="azimuth looks">{azimuth_looks}</property>
    <property name="filter strength">0.6</property>
    <property name="do unwrap">True</property>
    <property name="unwrapper name">snaphu_mcf</property>
    <property name="do ESD">True</property>
    <property name="region of interest">{roi}</property>
    <property name="geocode bounding box">{roi}</property>
    <property name="geocode dem filename">{dem_wgs84}</property>
    <property name="demFilename">{dem_wgs84}</property>
    <property name="geocode list">['merged/phsig.cor', 'merged/filt_topophase.unw', 'merged/los.rdr']</property>
    <component name="reference">
      <catalog>reference.xml</catalog>
    </component>
    <component name="secondary">
      <catalog>secondary.xml</catalog>
    </component>
  </component>
</topsApp>
""",
        encoding="utf-8",
    )
    return topsapp_xml


def extract_isce2_metadata(work_dir: Path) -> Dict[str, Any]:
    """Lee metadatos geométricos reales de `topsProc.xml` y XMLs de referencia."""
    meta: Dict[str, Any] = {}

    def _find_float(root: ET.Element, tags: List[str]) -> float | None:
        for tag in tags:
            for el in root.iter():
                name_attr = el.attrib.get("name", "")
                if el.tag.lower() == tag.lower() or name_attr.lower() == tag.lower():
                    val_el = el.find("value")
                    txt = val_el.text if val_el is not None and val_el.text else el.text
                    if txt:
                        try:
                            return float(txt.strip())
                        except ValueError:
                            pass
        return None

    proc_xml = work_dir / "topsProc.xml"
    if proc_xml.exists():
        try:
            root = ET.parse(proc_xml).getroot()
            bperps: List[float] = []
            for el in root.iter():
                tag_l = el.tag.lower()
                name_l = el.attrib.get("name", "").lower()
                if (
                    "bperp" in tag_l
                    or "bperp" in name_l
                    or "perpendicular_baseline" in tag_l
                    or "perpendicular_baseline" in name_l
                ):
                    val_el = el.find("value")
                    txt = val_el.text if val_el is not None and val_el.text else el.text
                    if txt:
                        try:
                            bperps.append(float(txt.strip()))
                        except ValueError:
                            pass
            if bperps:
                meta["baseline"] = sum(bperps) / len(bperps)
        except Exception:
            pass

    for iw_xml in sorted((work_dir / "reference").glob("IW*.xml")):
        try:
            root = ET.parse(iw_xml).getroot()
            heading = _find_float(root, ["orbitHeading", "heading"])
            if heading is not None:
                meta["heading"] = heading
            sr_near = _find_float(root, ["startingRange"])
            sr_far = _find_float(root, ["farRange"])
            if sr_near is not None:
                meta["slant_range_near"] = sr_near
            if sr_far is not None:
                meta["slant_range_far"] = sr_far
            pass_dir = None
            for el in root.iter():
                if el.attrib.get("name", "").lower() == "passdirection":
                    val_el = el.find("value")
                    txt = val_el.text if val_el is not None and val_el.text else el.text
                    if txt:
                        pass_dir = txt.strip().upper()
                        break
            if pass_dir in ("ASCENDING", "DESCENDING"):
                meta["pass_direction"] = pass_dir
            break
        except Exception:
            continue

    return meta


def locate_merged_file(merged_dir: Path, stem: str) -> Path:
    """Encuentra el archivo geocodificado de ISCE2 (soporta `.geo` o `.geo.vrt`)."""
    candidates = [
        merged_dir / f"{stem}.geo.vrt",
        merged_dir / f"{stem}.geo",
    ]
    for c in candidates:
        if c.exists():
            return c
    raise FileNotFoundError(f"No se encontró producto geocodificado ISCE2 para '{stem}' en {merged_dir}")


def locate_dem_file(merged_dir: Path, cached_tif: Path, dem_wgs84: Path) -> Path:
    """Resuelve el archivo DEM geocodificado para el empaquetado HyP3."""
    candidates = [
        cached_tif,
        merged_dir / "z.rdr.geo.vrt",
        merged_dir / "dem.crop.vrt",
        dem_wgs84,
    ]
    for c in candidates:
        if c.exists():
            return c
    raise FileNotFoundError(
        f"No se encontró ningún DEM válido en {merged_dir}, {cached_tif} ni {dem_wgs84}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run ISCE2 topsApp.py and package HyP3 ZIP")
    parser.add_argument("--slc1", required=True, type=Path)
    parser.add_argument("--slc2", required=True, type=Path)
    parser.add_argument("--granule1", required=True)
    parser.add_argument("--granule2", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--orbit-dir", required=True, type=Path)
    parser.add_argument("--dem-dir", required=True, type=Path)
    parser.add_argument("--bbox", required=True)
    parser.add_argument("--looks", default="20x4")
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()

    bbox = parse_bbox(args.bbox)
    range_looks, azimuth_looks = parse_looks(args.looks)
    args.work_dir.mkdir(parents=True, exist_ok=True)

    emit_stage("orbits", 30)
    orbit_char = download_orbits(args.slc1, args.slc2, args.orbit_dir)

    emit_stage("dem", 40)
    dem_wgs84, cached_dem_tif = prepare_dem(bbox, args.dem_dir, args.work_dir)

    emit_stage("swath_detect", 45)
    swaths1 = detect_swaths_for_bbox(args.slc1, bbox)
    swaths2 = detect_swaths_for_bbox(args.slc2, bbox)
    common_swaths = sorted(set(swaths1).intersection(swaths2)) or swaths1
    print(f"Detected intersecting sub-swaths: {common_swaths}", flush=True)

    write_topsapp_xmls(
        work_dir=args.work_dir,
        slc1_path=args.slc1,
        slc2_path=args.slc2,
        orbit_dir=args.orbit_dir,
        dem_wgs84=dem_wgs84,
        swaths=common_swaths,
        bbox=bbox,
        range_looks=range_looks,
        azimuth_looks=azimuth_looks,
    )

    emit_stage("isce2_topsapp", 55)
    env = os.environ.copy()
    env["OMP_NUM_THREADS"] = str(args.threads)
    env["OPENBLAS_NUM_THREADS"] = str(args.threads)
    env["MKL_NUM_THREADS"] = str(args.threads)

    topsapp_bin = "topsApp.py"
    isce_home = env.get("ISCE_HOME", "")
    if isce_home and (Path(isce_home) / "applications" / "topsApp.py").exists():
        topsapp_bin = str(Path(isce_home) / "applications" / "topsApp.py")
        cmd = [sys.executable, topsapp_bin, "--steps"]
    else:
        cmd = [topsapp_bin, "--steps"]

    subprocess.run(cmd, cwd=str(args.work_dir), env=env, check=True)

    emit_stage("packaging", 90)
    merged_dir = args.work_dir / "merged"
    unw_geo = locate_merged_file(merged_dir, "filt_topophase.unw")
    cor_geo = locate_merged_file(merged_dir, "phsig.cor")
    los_geo = locate_merged_file(merged_dir, "los.rdr")
    dem_geo = locate_dem_file(merged_dir, cached_dem_tif, dem_wgs84)

    isce_meta = extract_isce2_metadata(args.work_dir)
    out_zip = package_isce2_to_hyp3_zip(
        unw_geo_path=unw_geo,
        cor_geo_path=cor_geo,
        los_geo_path=los_geo,
        dem_geo_path=dem_geo,
        granule1=args.granule1,
        granule2=args.granule2,
        output_dir=args.output_dir,
        bbox=bbox,
        isce_meta=isce_meta,
        orbit_char=orbit_char,
        range_looks=range_looks,
        azimuth_looks=azimuth_looks,
        filter_alpha=0.6,
    )
    print(f"OUTPUT_ZIP:{out_zip}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
