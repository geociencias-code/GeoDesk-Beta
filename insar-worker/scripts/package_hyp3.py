#!/usr/bin/env python3
"""
package_hyp3.py
---------------
Empaqueta los rasters geocodificados de ISCE2 (topsApp.py) en un archivo ZIP
con formato y convenciones compatibles con ASF HyP3 (INSAR_GAMMA) para que
MintPy (`mintpy.load.processor = hyp3`) pueda apilarlos directamente junto con
productos descargados de HyP3 sin romper la línea temporal.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np
import pyproj
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio.warp import reproject
from scipy.ndimage import uniform_filter

SENTINEL1_WAVELENGTH_M = 0.055465763  # C-band (~5.405 GHz)

_HYP3_GAMMA_RE = re.compile(
    r"^S1[ABCD]{2}(_\d{8}T\d{6}){2}_(VV|HH)[PRO]\d{3}_INT\d{2}_G_[uw][ec][123F]_[0-9A-F]{4}$"
)
_GRANULE_INFO_RE = re.compile(
    r"^S1([ABCD])_IW_SLC__1[SD]([VH])[HV]?_(\d{8}T\d{6})_(\d{8}T\d{6})_(\d{6})_"
)


def parse_granule_metadata(granule: str) -> Dict[str, Any]:
    """Extrae satélite, polarización, fecha/hora y órbita absoluta de un granule S1."""
    m = _GRANULE_INFO_RE.search(granule)
    if m:
        sat, pol_ch, t_start, t_stop, abs_orb = m.groups()
        pol = "HH" if pol_ch == "H" else "VV"
        return {
            "sat": sat,
            "pol": pol,
            "start_str": t_start,
            "stop_str": t_stop,
            "start_dt": datetime.strptime(t_start, "%Y%m%dT%H%M%S"),
            "abs_orbit": int(abs_orb),
        }

    # Fallback genérico si el nombre tiene un formato ligeramente distinto
    sat_m = re.search(r"S1([ABCD])", granule)
    dt_m = re.findall(r"(\d{8}T\d{6})", granule)
    orb_m = re.search(r"_(\d{6})_", granule)
    if not dt_m:
        raise ValueError(f"No se pudo extraer fecha de adquisición del granule: {granule}")
    t_start = dt_m[0]
    t_stop = dt_m[1] if len(dt_m) > 1 else dt_m[0]
    return {
        "sat": sat_m.group(1) if sat_m else "A",
        "pol": "HH" if "1SH" in granule or "1DH" in granule else "VV",
        "start_str": t_start,
        "stop_str": t_stop,
        "start_dt": datetime.strptime(t_start, "%Y%m%dT%H%M%S"),
        "abs_orbit": int(orb_m.group(1)) if orb_m else 0,
    }


def build_product_name(
    granule1: str,
    granule2: str,
    orbit_char: str = "P",
    pixel_spacing: int = 80,
) -> str:
    """Construye un nombre de producto compatible con `shared_storage` y `mintpy.prep_hyp3`."""
    g1 = parse_granule_metadata(granule1)
    g2 = parse_granule_metadata(granule2)
    days = min(999, round(abs((g2["start_dt"] - g1["start_dt"]).total_seconds()) / 86400.0))
    orb = orbit_char if orbit_char in ("P", "R", "O") else "O"
    hash4 = hashlib.sha256(f"{granule1}:{granule2}".encode("utf-8")).hexdigest()[:4].upper()
    name = (
        f"S1{g1['sat']}{g2['sat']}_{g1['start_str']}_{g2['start_str']}_"
        f"{g1['pol']}{orb}{days:03d}_INT{pixel_spacing:02d}_G_ueF_{hash4}"
    )
    if not _HYP3_GAMMA_RE.match(name):
        raise ValueError(f"Nombre generado inválido para HyP3: {name}")
    return name


def utm_epsg_from_lat_lon(lat: float, lon: float) -> int:
    """Calcula el código EPSG UTM WGS84 correspondiente a (lat, lon)."""
    zone = int((lon + 180.0) / 6.0) + 1
    zone = max(1, min(60, zone))
    return (32600 if lat >= 0.0 else 32700) + zone


def detect_reference_grid(
    output_dir: Path,
    bbox: list[float],
    default_pixel_size: float = 80.0,
) -> Dict[str, Any]:
    """Inspecciona ZIPs existentes en `output_dir` para heredar exactamente su
    CRS UTM, tamaño de píxel y desplazamiento de origen sub-píxel.
    """
    if output_dir.exists():
        for zpath in sorted(output_dir.glob("*.zip")):
            try:
                with zipfile.ZipFile(zpath, "r") as zf:
                    unw_members = [n for n in zf.namelist() if n.endswith("_unw_phase.tif")]
                    if not unw_members:
                        continue
                    vsi_path = f"/vsizip/{zpath}/{unw_members[0]}"
                    with rasterio.open(vsi_path) as src:
                        epsg = src.crs.to_epsg() if src.crs else None
                        res_x = float(abs(src.transform.a))
                        res_y = float(abs(src.transform.e))
                        if epsg and res_x > 0 and res_y > 0:
                            return {
                                "epsg": int(epsg),
                                "pixel_size": res_x,
                                "origin_x_mod": float(src.bounds.left % res_x),
                                "origin_y_mod": float(src.bounds.bottom % res_y),
                                "source_zip": zpath.name,
                            }
            except Exception:
                continue

    lat_min, lon_min, lat_max, lon_max = bbox
    center_lat = 0.5 * (lat_min + lat_max)
    center_lon = 0.5 * (lon_min + lon_max)
    epsg = utm_epsg_from_lat_lon(center_lat, center_lon)
    half_px = 0.5 * default_pixel_size
    return {
        "epsg": epsg,
        "pixel_size": float(default_pixel_size),
        "origin_x_mod": half_px,
        "origin_y_mod": half_px,
        "source_zip": None,
    }


def _snap_down(val: float, step: float, mod: float) -> float:
    return np.floor((val - mod) / step) * step + mod


def _snap_up(val: float, step: float, mod: float) -> float:
    return np.ceil((val - mod) / step) * step + mod


def snap_bounds_to_grid(
    bbox: list[float],
    dst_epsg: int,
    pixel_size: float,
    origin_x_mod: float,
    origin_y_mod: float,
) -> Tuple[float, float, float, float, int, int, rasterio.Affine]:
    """Proyecta `bbox` [lat_min, lon_min, lat_max, lon_max] a UTM y lo ajusta
    al grid exacto definido por `(pixel_size, origin_x_mod, origin_y_mod)`.
    """
    lat_min, lon_min, lat_max, lon_max = bbox
    transformer = pyproj.Transformer.from_crs("EPSG:4326", f"EPSG:{dst_epsg}", always_xy=True)
    corners_lon = [lon_min, lon_max, lon_min, lon_max]
    corners_lat = [lat_min, lat_min, lat_max, lat_max]
    xs, ys = transformer.transform(corners_lon, corners_lat)

    xmin = float(_snap_down(min(xs), pixel_size, origin_x_mod))
    xmax = float(_snap_up(max(xs), pixel_size, origin_x_mod))
    ymin = float(_snap_down(min(ys), pixel_size, origin_y_mod))
    ymax = float(_snap_up(max(ys), pixel_size, origin_y_mod))

    width = max(1, int(round((xmax - xmin) / pixel_size)))
    height = max(1, int(round((ymax - ymin) / pixel_size)))
    # Reajustar xmax/ymax exactos tras redondear dimensiones
    xmax = xmin + width * pixel_size
    ymax = ymin + height * pixel_size
    transform = from_origin(xmin, ymax, pixel_size, pixel_size)
    return xmin, ymin, xmax, ymax, width, height, transform


def _warp_isce_band(
    src_path: Path,
    band_idx: int,
    dst_epsg: int,
    dst_transform: rasterio.Affine,
    width: int,
    height: int,
    treat_zero_as_nodata: bool = False,
    resampling: Resampling = Resampling.bilinear,
) -> np.ndarray:
    """Reproyecta una banda geocodificada de ISCE2 (EPSG:4326) al grid UTM destino."""
    with rasterio.open(str(src_path)) as src:
        arr = src.read(band_idx).astype(np.float32)
        if src.nodata is not None and not np.isnan(src.nodata):
            arr = np.where(arr == np.float32(src.nodata), np.nan, arr)
        if treat_zero_as_nodata:
            arr = np.where(arr == 0.0, np.nan, arr)
        src_crs = src.crs or rasterio.CRS.from_epsg(4326)
        src_transform = src.transform

    dst = np.full((height, width), np.nan, dtype=np.float32)
    reproject(
        source=arr,
        destination=dst,
        src_transform=src_transform,
        src_crs=src_crs,
        src_nodata=np.nan,
        dst_transform=dst_transform,
        dst_crs=f"EPSG:{dst_epsg}",
        dst_nodata=np.nan,
        resampling=resampling,
    )
    return dst


def _select_reference_point(
    corr: np.ndarray,
    valid_mask: np.ndarray,
) -> Tuple[int, int]:
    """Selecciona el píxel de referencia con mayor coherencia promedio 3x3."""
    if not np.any(valid_mask):
        raise ValueError("No hay píxeles válidos en el interferograma tras reproyectar.")

    filled = np.where(valid_mask & np.isfinite(corr), corr, 0.0).astype(np.float64)
    counts = uniform_filter(valid_mask.astype(np.float64), size=3, mode="constant", cval=0.0)
    mean_coh = uniform_filter(filled, size=3, mode="constant", cval=0.0)

    # Priorizar vecindarios 3x3 completamente válidos
    full_3x3 = valid_mask & (counts >= 0.99)
    if np.any(full_3x3):
        score = np.where(full_3x3, mean_coh, -1.0)
    else:
        score = np.where(valid_mask, filled, -1.0)

    idx = int(np.argmax(score))
    ref_y, ref_x = divmod(idx, corr.shape[1])
    return int(ref_y), int(ref_x)


def _write_geotiff(
    out_path: Path,
    data: np.ndarray,
    epsg: int,
    transform: rasterio.Affine,
    dtype: str,
    nodata: float,
) -> None:
    height, width = data.shape
    profile = {
        "driver": "GTiff",
        "height": height,
        "width": width,
        "count": 1,
        "dtype": dtype,
        "crs": f"EPSG:{epsg}",
        "transform": transform,
        "nodata": nodata,
        "compress": "deflate",
        "tiled": True,
        "blockxsize": min(256, max(16, (width + 15) // 16 * 16)),
        "blockysize": min(256, max(16, (height + 15) // 16 * 16)),
    }
    with rasterio.open(str(out_path), "w", **profile) as dst:
        dst.write(data.astype(dtype), 1)


def write_hyp3_metadata_txt(out_path: Path, meta: Dict[str, Any]) -> None:
    """Escribe el archivo .txt de parámetros compatible con `mintpy.prep_hyp3`.

    Regla estricta de MintPy: cada línea debe tener `Clave: Valor`, sin líneas
    en blanco ni comentarios.
    """
    lines = [
        f"Reference Granule: {meta['reference_granule']}",
        f"Secondary Granule: {meta['secondary_granule']}",
        f"Reference Pass Direction: {meta['pass_direction']}",
        f"Reference Orbit Number: {meta['reference_orbit']}",
        f"Secondary Pass Direction: {meta['pass_direction']}",
        f"Secondary Orbit Number: {meta['secondary_orbit']}",
        f"Baseline: {meta['baseline']:.4f}",
        f"UTC time: {meta['utc_time']:.6f}",
        f"Heading: {meta['heading']:.7f}",
        f"Spacecraft height: {meta['spacecraft_height']:.9f}",
        f"Earth radius at nadir: {meta['earth_radius']:.4f}",
        f"Slant range near: {meta['slant_range_near']:.4f}",
        f"Slant range center: {meta['slant_range_center']:.4f}",
        f"Slant range far: {meta['slant_range_far']:.4f}",
        f"Range looks: {meta['range_looks']}",
        f"Azimuth looks: {meta['azimuth_looks']}",
        "INSAR phase filter: adf",
        f"Phase filter parameter: {meta['filter_alpha']}",
        f"Resolution of output (m): {meta['pixel_spacing']}",
        "Range bandpass filter: no",
        "Azimuth bandpass filter: no",
        "DEM source: GLO-30",
        f"DEM resolution (m): {meta['pixel_spacing'] * 2}",
        "Unwrapping type: mcf",
        f"Phase at reference point: {meta['ref_phase']:.4f}",
        f"Y coordinate of the reference point in the map projection: {meta['ref_y_utm']:.4f}",
        f"X coordinate of the reference point in the map projection: {meta['ref_x_utm']:.4f}",
        f"Latitude of the reference point (WGS84): {meta['ref_lat']:.8f}",
        f"Longitude of the reference point (WGS84): {meta['ref_lon']:.8f}",
        "Unwrapping threshold: none",
        "Speckle filter: no",
    ]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def package_isce2_to_hyp3_zip(
    unw_geo_path: Path,
    cor_geo_path: Path,
    los_geo_path: Path,
    dem_geo_path: Path,
    granule1: str,
    granule2: str,
    output_dir: Path,
    bbox: list[float],
    isce_meta: Optional[Dict[str, Any]] = None,
    orbit_char: str = "P",
    range_looks: int = 20,
    azimuth_looks: int = 4,
    filter_alpha: float = 0.6,
) -> Path:
    """Convierte los productos geocodificados de ISCE2 en un ZIP HyP3 atómico."""
    output_dir.mkdir(parents=True, exist_ok=True)
    pixel_spacing = int(20 * azimuth_looks)
    product_name = build_product_name(
        granule1, granule2, orbit_char=orbit_char, pixel_spacing=pixel_spacing
    )

    grid = detect_reference_grid(output_dir, bbox, default_pixel_size=float(pixel_spacing))
    dst_epsg = int(grid["epsg"])
    pixel_size = float(grid["pixel_size"])
    _, _, _, _, width, height, dst_transform = snap_bounds_to_grid(
        bbox=bbox,
        dst_epsg=dst_epsg,
        pixel_size=pixel_size,
        origin_x_mod=float(grid["origin_x_mod"]),
        origin_y_mod=float(grid["origin_y_mod"]),
    )

    # En ISCE2 filt_topophase.unw.geo: banda 1 = amplitud (0 fuera de swath), banda 2 = fase unwrapped
    amp_raw = _warp_isce_band(
        unw_geo_path, 1, dst_epsg, dst_transform, width, height, treat_zero_as_nodata=True
    )
    unw_raw = _warp_isce_band(
        unw_geo_path, 2, dst_epsg, dst_transform, width, height, treat_zero_as_nodata=False
    )
    corr_raw = _warp_isce_band(
        cor_geo_path, 1, dst_epsg, dst_transform, width, height, treat_zero_as_nodata=False
    )
    inc_deg = _warp_isce_band(
        los_geo_path, 1, dst_epsg, dst_transform, width, height, treat_zero_as_nodata=True
    )
    az_deg = _warp_isce_band(
        los_geo_path, 2, dst_epsg, dst_transform, width, height, treat_zero_as_nodata=False
    )
    dem_raw = _warp_isce_band(
        dem_geo_path, 1, dst_epsg, dst_transform, width, height, treat_zero_as_nodata=False
    )

    valid_mask = (
        np.isfinite(amp_raw)
        & (amp_raw > 0.0)
        & np.isfinite(unw_raw)
        & np.isfinite(corr_raw)
        & np.isfinite(inc_deg)
        & np.isfinite(az_deg)
    )

    ref_py, ref_px = _select_reference_point(corr_raw, valid_mask)
    ref_phase_raw = float(unw_raw[ref_py, ref_px])

    # Restar fase en el punto de referencia; nodata = 0.0 igual que HyP3
    unw_shifted = np.where(valid_mask, unw_raw - ref_phase_raw, 0.0).astype(np.float32)
    corr_out = np.where(valid_mask, np.clip(corr_raw, 0.0, 1.0), 0.0).astype(np.float32)
    amp_out = np.where(valid_mask, amp_raw, 0.0).astype(np.float32)
    dem_valid = valid_mask & np.isfinite(dem_raw)
    dem_out = np.where(dem_valid, dem_raw, 0.0).astype(np.float32)

    # Conversión exacta ISCE2 (incidencia desde nadir, azimut CCW desde Norte en grados)
    # -> HyP3 GAMMA (lv_theta desde horizontal en rad, lv_phi CCW desde Este en rad)
    lv_theta = np.where(valid_mask, np.deg2rad(90.0 - inc_deg), 0.0).astype(np.float32)
    lv_phi_wrapped = ((np.deg2rad(az_deg + 90.0) + np.pi) % (2.0 * np.pi)) - np.pi
    lv_phi = np.where(valid_mask, lv_phi_wrapped, 0.0).astype(np.float32)

    # Desplazamientos físicos en metros (positivo = hacia el satélite / uplift)
    los_disp = np.where(
        valid_mask,
        -unw_shifted * (SENTINEL1_WAVELENGTH_M / (4.0 * np.pi)),
        0.0,
    ).astype(np.float32)
    sin_theta = np.sin(lv_theta)
    vert_disp = np.where(
        valid_mask & (sin_theta > 0.1),
        los_disp / np.where(sin_theta > 0.1, sin_theta, 1.0),
        0.0,
    ).astype(np.float32)
    water_mask = np.where(valid_mask, 1, 0).astype(np.uint8)

    # Coordenadas del punto de referencia para el .txt
    ref_x_utm, ref_y_utm = rasterio.transform.xy(dst_transform, ref_py, ref_px, offset="center")
    to_wgs84 = pyproj.Transformer.from_crs(f"EPSG:{dst_epsg}", "EPSG:4326", always_xy=True)
    ref_lon, ref_lat = to_wgs84.transform(ref_x_utm, ref_y_utm)

    g1_meta = parse_granule_metadata(granule1)
    g2_meta = parse_granule_metadata(granule2)
    dt_ref = g1_meta["start_dt"]
    default_utc = dt_ref.hour * 3600.0 + dt_ref.minute * 60.0 + float(dt_ref.second)

    meta_in = isce_meta or {}
    heading = float(meta_in.get("heading", 192.1370129)) % 360.0
    pass_dir = str(meta_in.get("pass_direction", "")).upper()
    if pass_dir not in ("ASCENDING", "DESCENDING"):
        signed_h = heading - 360.0
        pass_dir = "ASCENDING" if abs(signed_h) < 90.0 else "DESCENDING"

    sr_near = float(meta_in.get("slant_range_near", 799062.1708))
    sr_far = float(meta_in.get("slant_range_far", 956493.9708))
    sr_center = float(meta_in.get("slant_range_center", 0.5 * (sr_near + sr_far)))

    txt_meta = {
        "reference_granule": granule1,
        "secondary_granule": granule2,
        "pass_direction": pass_dir,
        "reference_orbit": g1_meta["abs_orbit"],
        "secondary_orbit": g2_meta["abs_orbit"],
        "baseline": float(meta_in.get("baseline", 0.0)),
        "utc_time": float(meta_in.get("utc_time", default_utc)),
        "heading": heading,
        "spacecraft_height": float(meta_in.get("spacecraft_height", 697838.419)),
        "earth_radius": float(meta_in.get("earth_radius", 6377057.3665)),
        "slant_range_near": sr_near,
        "slant_range_center": sr_center,
        "slant_range_far": sr_far,
        "range_looks": int(range_looks),
        "azimuth_looks": int(azimuth_looks),
        "filter_alpha": float(filter_alpha),
        "pixel_spacing": int(pixel_spacing),
        "ref_phase": ref_phase_raw,
        "ref_y_utm": float(ref_y_utm),
        "ref_x_utm": float(ref_x_utm),
        "ref_lat": float(ref_lat),
        "ref_lon": float(ref_lon),
    }

    final_zip = output_dir / f"{product_name}.zip"
    tmp_zip = output_dir / f".{product_name}.zip.tmp"

    with tempfile.TemporaryDirectory(prefix="hyp3_pkg_") as stage_tmp:
        prod_dir = Path(stage_tmp) / product_name
        prod_dir.mkdir(parents=True, exist_ok=True)

        _write_geotiff(prod_dir / f"{product_name}_unw_phase.tif", unw_shifted, dst_epsg, dst_transform, "float32", 0.0)
        _write_geotiff(prod_dir / f"{product_name}_corr.tif", corr_out, dst_epsg, dst_transform, "float32", 0.0)
        _write_geotiff(prod_dir / f"{product_name}_dem.tif", dem_out, dst_epsg, dst_transform, "float32", 0.0)
        _write_geotiff(prod_dir / f"{product_name}_lv_theta.tif", lv_theta, dst_epsg, dst_transform, "float32", 0.0)
        _write_geotiff(prod_dir / f"{product_name}_lv_phi.tif", lv_phi, dst_epsg, dst_transform, "float32", 0.0)
        _write_geotiff(prod_dir / f"{product_name}_los_disp.tif", los_disp, dst_epsg, dst_transform, "float32", 0.0)
        _write_geotiff(prod_dir / f"{product_name}_vert_disp.tif", vert_disp, dst_epsg, dst_transform, "float32", 0.0)
        _write_geotiff(prod_dir / f"{product_name}_amp.tif", amp_out, dst_epsg, dst_transform, "float32", 0.0)
        _write_geotiff(prod_dir / f"{product_name}_water_mask.tif", water_mask, dst_epsg, dst_transform, "uint8", 255)
        write_hyp3_metadata_txt(prod_dir / f"{product_name}.txt", txt_meta)

        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for item in sorted(prod_dir.iterdir()):
                zf.write(item, arcname=f"{product_name}/{item.name}")

    # Autoverificación del ZIP antes del rename atómico
    required_suffixes = [
        "_unw_phase.tif",
        "_corr.tif",
        "_dem.tif",
        "_lv_theta.tif",
        "_lv_phi.tif",
        ".txt",
    ]
    with zipfile.ZipFile(tmp_zip, "r") as zf:
        names = set(zf.namelist())
        for suf in required_suffixes:
            expected_member = f"{product_name}/{product_name}{suf}"
            if expected_member not in names:
                tmp_zip.unlink(missing_ok=True)
                raise RuntimeError(f"Falta miembro requerido en ZIP generado: {expected_member}")

    os.replace(tmp_zip, final_zip)
    return final_zip
