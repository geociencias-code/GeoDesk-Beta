"""
utils/insar_analytics.py
------------------------
Motor analítico científico para los datos InSAR multi-anuales de GeoDesk SV.

Contiene dos capas claramente separadas:
1. Funciones numéricas puras (NumPy) para empalme píxel a píxel entre años,
   regresión de velocidad lineal OLS con incertidumbre, descomposición conjunta
   lineal + armónica estacional, detección de anomalías (> ±2σ), proyecciones
   LOS/Vertical y extracción de perfiles por transecta.
2. Cargador cacheado sobre los archivos Parquet (series temporales Fase 1 y
   capas auxiliares Fase 2: DEM, coherencia y ángulo de incidencia) más los
   constructores de respuesta para la API pública de visualización.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import logging
import math
import threading
from typing import Any, Optional

import numpy as np

logger = logging.getLogger(__name__)

_EARTH_RADIUS_M = 6_371_000.0
_DEFAULT_INCIDENCE_DEG = 39.0

CONSTELLATION_EVENT = {
    "type": "constellation_transition",
    "start": "2026-05-15",
    "end": "2026-08-15",
    "label": "Transición Sentinel-1A → Sentinel-1D",
    "description": "Incorporación de pares Sentinel-1C/1D y continuidad de línea de base en 2026.",
}

VOLCANO_METADATA: dict[str, dict[str, Any]] = {
    "santa_ana": {
        "name": "Volcán de Santa Ana (Ilamatepec)",
        "short_name": "Santa Ana",
        "lat": 13.8533,
        "lon": -89.6300,
        "bbox": [13.80, -89.68, 13.90, -89.58],
        "track": 128,
        "frame": 547,
        "summit_elevation_m": 2381,
        "region": "Santa Ana / Sonsonate",
        "volcano_type": "Estratovolcán",
        "default_ref_lat": 13.812,
        "default_ref_lon": -89.668,
    },
    "san_salvador": {
        "name": "Volcán de San Salvador (Quezaltepeque)",
        "short_name": "San Salvador",
        "lat": 13.7342,
        "lon": -89.2847,
        "bbox": [13.68, -89.34, 13.78, -89.23],
        "track": 128,
        "frame": 547,
        "summit_elevation_m": 1893,
        "region": "San Salvador / La Libertad",
        "volcano_type": "Estratovolcán complejo",
        "default_ref_lat": 13.692,
        "default_ref_lon": -89.328,
    },
    "san_miguel": {
        "name": "Volcán de San Miguel (Chaparrastique)",
        "short_name": "San Miguel",
        "lat": 13.4331,
        "lon": -88.2694,
        "bbox": [13.38, -88.32, 13.48, -88.21],
        "track": 128,
        "frame": 547,
        "summit_elevation_m": 2130,
        "region": "San Miguel",
        "volcano_type": "Estratovolcán",
        "default_ref_lat": 13.392,
        "default_ref_lon": -88.308,
    },
    "san_vicente": {
        "name": "Volcán de San Vicente (Chinchontepec)",
        "short_name": "San Vicente",
        "lat": 13.5961,
        "lon": -88.8378,
        "bbox": [13.54, -88.89, 13.65, -88.78],
        "track": 128,
        "frame": 547,
        "summit_elevation_m": 2182,
        "region": "San Vicente / La Paz",
        "volcano_type": "Estratovolcán doble",
        "default_ref_lat": 13.552,
        "default_ref_lon": -88.878,
    },
    "ilopango": {
        "name": "Caldera de Ilopango",
        "short_name": "Ilopango",
        "lat": 13.6717,
        "lon": -89.0533,
        "bbox": [13.62, -89.11, 13.72, -89.00],
        "track": 128,
        "frame": 547,
        "summit_elevation_m": 440,
        "region": "San Salvador / Cuscatlán / La Paz",
        "volcano_type": "Caldera volcánica",
        "default_ref_lat": 13.632,
        "default_ref_lon": -89.098,
    },
}


def _clean_float(val: Any, digits: int = 3) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, digits)


def _dates_to_decimal_years(dates: list[str]) -> np.ndarray:
    """Convierte fechas ISO YYYY-MM-DD a años decimales respecto a la primera fecha."""
    if not dates:
        return np.array([], dtype=np.float64)
    dts = [datetime.strptime(d[:10], "%Y-%m-%d") for d in dates]
    t0 = dts[0]
    return np.array([(dt - t0).total_seconds() / (365.25 * 86400.0) for dt in dts], dtype=np.float64)


def _haversine_m(lat1: Any, lon1: Any, lat2: Any, lon2: Any) -> np.ndarray:
    """Distancia geodésica aproximada en metros (fórmula de Haversine vectorizada)."""
    phi1 = np.deg2rad(lat1)
    phi2 = np.deg2rad(lat2)
    dphi = np.deg2rad(lat2 - lat1)
    dlam = np.deg2rad(lon2 - lon1)
    a = np.sin(dphi / 2.0) ** 2 + np.cos(phi1) * np.cos(phi2) * np.sin(dlam / 2.0) ** 2
    return 2.0 * _EARTH_RADIUS_M * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def _last_finite_per_pixel(arr: np.ndarray) -> np.ndarray:
    """Retorna el último valor finito a lo largo del eje temporal (axis=0)."""
    T = arr.shape[0]
    valid = np.isfinite(arr)
    rev_valid = valid[::-1]
    has_valid = np.any(valid, axis=0)
    last_rev_idx = np.argmax(rev_valid, axis=0)
    last_idx = (T - 1) - last_rev_idx
    gathered = np.take_along_axis(arr, last_idx[None, :, :], axis=0)[0]
    return np.where(has_valid, gathered, np.nan).astype(np.float32)


def _first_finite_per_pixel(arr: np.ndarray) -> np.ndarray:
    """Retorna el primer valor finito a lo largo del eje temporal (axis=0)."""
    valid = np.isfinite(arr)
    has_valid = np.any(valid, axis=0)
    first_idx = np.argmax(valid, axis=0)
    gathered = np.take_along_axis(arr, first_idx[None, :, :], axis=0)[0]
    return np.where(has_valid, gathered, np.nan).astype(np.float32)


# ---------------------------------------------------------------------------
# 1. Núcleo científico puro (NumPy)
# ---------------------------------------------------------------------------

def stitch_yearly_cubes(
    yearly_cubes: list[tuple[int, list[str], np.ndarray]],
) -> tuple[list[str], np.ndarray, list[dict[str, Any]]]:
    """
    Empalma cubos anuales (T_y, H, W) píxel por píxel manteniendo la continuidad
    física entre años consecutivos y eliminando fechas duplicadas en la frontera.
    """
    ordered = sorted(
        [(int(y), list(d), np.asarray(c, dtype=np.float32)) for y, d, c in yearly_cubes if len(d) > 0 and c.shape[0] > 0],
        key=lambda item: item[0],
    )
    if not ordered:
        raise ValueError("No hay cubos anuales válidos para empalmar.")

    stitched_chunks: list[np.ndarray] = []
    all_dates: list[str] = []
    year_boundaries: list[dict[str, Any]] = []
    prev_end_per_pixel: Optional[np.ndarray] = None

    for idx, (year, dates_y, cube_y) in enumerate(ordered):
        if len(dates_y) != cube_y.shape[0]:
            raise ValueError(f"Cantidad de fechas ({len(dates_y)}) != eje temporal ({cube_y.shape[0]}) en año {year}.")

        if idx == 0 or prev_end_per_pixel is None:
            shifted = cube_y.copy()
        else:
            first_curr = _first_finite_per_pixel(cube_y)
            valid_prev = np.isfinite(prev_end_per_pixel)
            fallback_prev = float(np.nanmedian(prev_end_per_pixel)) if np.any(valid_prev) else 0.0
            prev_filled = np.where(valid_prev, prev_end_per_pixel, fallback_prev).astype(np.float32)
            curr_filled = np.where(np.isfinite(first_curr), first_curr, 0.0).astype(np.float32)
            shifted = (cube_y - curr_filled[None, :, :] + prev_filled[None, :, :]).astype(np.float32)

        start_slice = 0
        if all_dates and dates_y[0] == all_dates[-1]:
            start_slice = 1

        used_cube = shifted[start_slice:]
        used_dates = dates_y[start_slice:]

        if used_cube.shape[0] > 0:
            stitched_chunks.append(used_cube)
            all_dates.extend(used_dates)
            prev_end_per_pixel = _last_finite_per_pixel(used_cube)
            year_boundaries.append({
                "year": year,
                "start_date": used_dates[0],
                "end_date": used_dates[-1],
                "n_epochs": len(used_dates),
            })
        elif shifted.shape[0] > 0:
            prev_end_per_pixel = _last_finite_per_pixel(shifted)

    if not stitched_chunks:
        raise ValueError("No quedaron épocas válidas después del empalme multi-anual.")

    full_cube = np.concatenate(stitched_chunks, axis=0).astype(np.float32)
    return all_dates, full_cube, year_boundaries


def apply_projection(
    arr: Any,
    projection: str = "los",
    incidence_deg: Optional[Any] = None,
) -> np.ndarray:
    """
    Proyecta deformación LOS a desplazamiento vertical aproximado (Fase 2):
        d_vert ≈ d_LOS / cos(θ)
    Asume componente horizontal despreciable frente a la vertical (útil en fuentes
    profundas bajo ángulo único descendente, pero sujeto a sesgos en laderas).
    """
    data = np.asarray(arr, dtype=np.float32)
    if projection == "los":
        return data.copy()
    if projection != "vertical":
        raise ValueError(f"Proyección no soportada: '{projection}'. Use 'los' o 'vertical'.")

    if incidence_deg is None:
        theta_deg = np.float32(_DEFAULT_INCIDENCE_DEG)
    else:
        inc_arr = np.asarray(incidence_deg, dtype=np.float32)
        theta_deg = np.where(
            np.isfinite(inc_arr),
            np.clip(inc_arr, 15.0, 65.0),
            np.float32(_DEFAULT_INCIDENCE_DEG),
        )
    cos_theta = np.cos(np.deg2rad(theta_deg)).astype(np.float32)
    return (data / cos_theta).astype(np.float32)


def compute_pixel_velocities(
    t_yr: np.ndarray,
    disp: np.ndarray,
    min_epochs: int = 3,
) -> dict[str, np.ndarray]:
    """
    Calcula por píxel (vectorizado sobre H×W):
    - vel_mm_yr: pendiente OLS lineal (mm/año)
    - vel_std_mm_yr: incertidumbre ±1σ de la pendiente (mm/año)
    - r2: coeficiente de determinación
    - cum_mm: cambio neto (última época válida - primera época válida)
    - valid_count: número de épocas finitas por píxel
    """
    disp_f = np.asarray(disp, dtype=np.float64)
    t_arr = np.asarray(t_yr, dtype=np.float64)[:, None, None]

    mask = np.isfinite(disp_f) & np.isfinite(t_arr)
    n = mask.sum(axis=0)
    n_safe = np.maximum(n, 1)

    y0 = np.where(mask, disp_f, 0.0)
    t0 = np.where(mask, t_arr, 0.0)

    t_mean = t0.sum(axis=0) / n_safe
    y_mean = y0.sum(axis=0) / n_safe

    dt = np.where(mask, t0 - t_mean[None, :, :], 0.0)
    dy = np.where(mask, y0 - y_mean[None, :, :], 0.0)

    sxx = (dt * dt).sum(axis=0)
    sxy = (dt * dy).sum(axis=0)
    syy = (dy * dy).sum(axis=0)

    valid_pix = (n >= min_epochs) & (sxx > 1e-12)
    slope = np.where(valid_pix, sxy / np.where(sxx > 1e-12, sxx, 1.0), np.nan)
    intercept = y_mean - slope * t_mean

    pred = slope[None, :, :] * t0 + intercept[None, :, :]
    res = np.where(mask, y0 - pred, 0.0)
    rss = (res * res).sum(axis=0)

    dof = np.maximum(n - 2, 1)
    s2 = rss / dof
    vel_std = np.where(
        valid_pix & (n > 2),
        np.sqrt(np.maximum(s2 / np.where(sxx > 1e-12, sxx, 1.0), 0.0)),
        np.nan,
    )

    r2 = np.where(
        valid_pix & (syy > 1e-12),
        np.clip(1.0 - rss / np.where(syy > 1e-12, syy, 1.0), 0.0, 1.0),
        np.where(valid_pix, 0.0, np.nan),
    )

    first_v = _first_finite_per_pixel(disp_f)
    last_v = _last_finite_per_pixel(disp_f)
    cum_mm = np.where(n >= 2, last_v - first_v, np.nan)

    return {
        "vel_mm_yr": slope.astype(np.float32),
        "vel_std_mm_yr": vel_std.astype(np.float32),
        "r2": r2.astype(np.float32),
        "cum_mm": cum_mm.astype(np.float32),
        "valid_count": n.astype(np.int32),
    }


def fit_linear_seasonal(t_yr: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    """
    Ajuste conjunto Lineal + Armónicos Anual y Semestral sobre una serie 1D:
        d(t) = v·t + a1·cos(2πt) + b1·sin(2πt) + a2·cos(4πt) + b2·sin(4πt) + c
    Si la serie abarca menos de 1.2 años o tiene < 10 épocas, usa modelo lineal simple.
    """
    t_arr = np.asarray(t_yr, dtype=np.float64)
    y_arr = np.asarray(y, dtype=np.float64)
    n_total = len(t_arr)

    mask = np.isfinite(t_arr) & np.isfinite(y_arr)
    t_v = t_arr[mask]
    y_v = y_arr[mask]

    empty_arr = [None] * n_total
    if len(y_v) < 3 or float(t_v.max() - t_v.min()) <= 1e-6:
        return {
            "has_seasonal_fit": False,
            "velocity_mm_yr": None,
            "velocity_std_mm_yr": None,
            "r2": None,
            "annual_amplitude_mm": None,
            "semiannual_amplitude_mm": None,
            "residual_rmse_mm": None,
            "residual_sigma_mm": None,
            "trend": empty_arr,
            "seasonal": empty_arr,
            "model": empty_arr,
            "residuals": empty_arr,
            "anomaly_indices": [],
        }

    t_span = float(t_v.max() - t_v.min())
    use_seasonal = (t_span >= 1.2) and (len(y_v) >= 10)

    if use_seasonal:
        w1 = 2.0 * np.pi * t_v
        w2 = 4.0 * np.pi * t_v
        X = np.column_stack([np.ones_like(t_v), t_v, np.cos(w1), np.sin(w1), np.cos(w2), np.sin(w2)])
    else:
        X = np.column_stack([np.ones_like(t_v), t_v])

    beta, _, _, _ = np.linalg.lstsq(X, y_v, rcond=None)
    model_v = X @ beta
    trend_v = beta[0] + beta[1] * t_v
    seasonal_v = (model_v - trend_v) if use_seasonal else np.zeros_like(y_v)
    res_v = y_v - model_v

    dof = max(1, len(y_v) - X.shape[1])
    s2 = float(np.sum(res_v ** 2) / dof)
    cov = s2 * np.linalg.pinv(X.T @ X)
    vel_std = float(np.sqrt(max(0.0, cov[1, 1])))

    ss_tot = float(np.sum((y_v - np.mean(y_v)) ** 2))
    r2 = float(np.clip(1.0 - np.sum(res_v ** 2) / ss_tot, 0.0, 1.0)) if ss_tot > 1e-12 else 0.0

    annual_amp = float(np.hypot(beta[2], beta[3])) if use_seasonal else 0.0
    semi_amp = float(np.hypot(beta[4], beta[5])) if use_seasonal else 0.0
    rmse = float(np.sqrt(np.mean(res_v ** 2)))
    res_sigma = float(np.std(res_v, ddof=1)) if len(res_v) > 2 else rmse

    trend_full = list(empty_arr)
    seasonal_full = list(empty_arr)
    model_full = list(empty_arr)
    res_full = list(empty_arr)
    anomaly_indices: list[int] = []

    valid_idx = np.flatnonzero(mask)
    for j, orig_i in enumerate(valid_idx):
        trend_full[int(orig_i)] = round(float(trend_v[j]), 3)
        seasonal_full[int(orig_i)] = round(float(seasonal_v[j]), 3)
        model_full[int(orig_i)] = round(float(model_v[j]), 3)
        r_val = float(res_v[j])
        res_full[int(orig_i)] = round(r_val, 3)
        if res_sigma > 1e-9 and abs(r_val) > 2.0 * res_sigma:
            anomaly_indices.append(int(orig_i))

    return {
        "has_seasonal_fit": use_seasonal,
        "velocity_mm_yr": _clean_float(beta[1], 3),
        "velocity_std_mm_yr": _clean_float(vel_std, 3),
        "r2": _clean_float(r2, 4),
        "annual_amplitude_mm": _clean_float(annual_amp, 2),
        "semiannual_amplitude_mm": _clean_float(semi_amp, 2),
        "residual_rmse_mm": _clean_float(rmse, 2),
        "residual_sigma_mm": _clean_float(res_sigma, 2),
        "trend": trend_full,
        "seasonal": seasonal_full,
        "model": model_full,
        "residuals": res_full,
        "anomaly_indices": anomaly_indices,
    }


def _simple_ols_slope(t: np.ndarray, y: np.ndarray) -> Optional[float]:
    if len(t) < 3:
        return None
    dt = t - np.mean(t)
    sxx = float(np.sum(dt * dt))
    if sxx <= 1e-12:
        return None
    return float(np.sum(dt * (y - np.mean(y))) / sxx)


def compute_trend_change(t_yr: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    """
    Compara la tasa reciente (últimos 12 meses o último tercio de la serie)
    contra la tasa histórica previa para generar un indicador descriptivo de cambio.
    """
    t_arr = np.asarray(t_yr, dtype=np.float64)
    y_arr = np.asarray(y, dtype=np.float64)
    mask = np.isfinite(t_arr) & np.isfinite(y_arr)
    t = t_arr[mask]
    yv = y_arr[mask]

    if len(yv) < 6:
        vel_full = _simple_ols_slope(t, yv)
        return {
            "status": "estable",
            "vel_full_mm_yr": _clean_float(vel_full, 2),
            "vel_historical_mm_yr": _clean_float(vel_full, 2),
            "vel_recent_mm_yr": None,
            "delta_rate_mm_yr": None,
            "recent_window_start_yr": None,
        }

    vel_full = _simple_ols_slope(t, yv)
    t_end = float(t[-1])
    recent_mask = t >= (t_end - 1.0)
    hist_mask = ~recent_mask

    if not (
        np.sum(recent_mask) >= 5
        and np.sum(hist_mask) >= 5
        and (t[recent_mask].max() - t[recent_mask].min()) >= 0.25
        and (t[hist_mask].max() - t[hist_mask].min()) >= 0.25
    ):
        split_idx = min(len(t) - 4, max(3, int(math.floor(len(t) * 0.67))))
        hist_mask = np.zeros(len(t), dtype=bool)
        hist_mask[:split_idx] = True
        recent_mask = ~hist_mask

    vel_hist = _simple_ols_slope(t[hist_mask], yv[hist_mask])
    vel_rec = _simple_ols_slope(t[recent_mask], yv[recent_mask])
    delta = (vel_rec - vel_hist) if (vel_rec is not None and vel_hist is not None) else None

    if delta is not None and abs(delta) >= 10.0:
        status = "aceleracion_reciente"
    elif vel_full is not None and abs(vel_full) >= 5.0:
        status = "tendencia_sostenida"
    else:
        status = "estable"

    return {
        "status": status,
        "vel_full_mm_yr": _clean_float(vel_full, 2),
        "vel_historical_mm_yr": _clean_float(vel_hist, 2),
        "vel_recent_mm_yr": _clean_float(vel_rec, 2),
        "delta_rate_mm_yr": _clean_float(delta, 2),
        "recent_window_start_idx": int(np.flatnonzero(mask)[np.flatnonzero(recent_mask)[0]]) if np.any(recent_mask) else None,
    }


def extract_transect_profile(
    lats: np.ndarray,
    lons: np.ndarray,
    vel_2d: np.ndarray,
    cum_2d: np.ndarray,
    height_2d: Optional[np.ndarray],
    coh_2d: Optional[np.ndarray],
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
    center_lat: float,
    center_lon: float,
    n_samples: int = 80,
    signed_from_center: bool = True,
) -> dict[str, Any]:
    """
    Extrae un perfil espacial lineal entre (start_lat, start_lon) y (end_lat, end_lon)
    muestreando velocidad, deformación acumulada, elevación DEM y coherencia.
    """
    lats_arr = np.asarray(lats, dtype=np.float64)
    lons_arr = np.asarray(lons, dtype=np.float64)
    n_samples = max(10, min(200, int(n_samples)))

    q_lats = np.linspace(start_lat, end_lat, n_samples)
    q_lons = np.linspace(start_lon, end_lon, n_samples)

    total_len_km = float(_haversine_m(start_lat, start_lon, end_lat, end_lon) / 1000.0)
    raw_dist_km = _haversine_m(start_lat, start_lon, q_lats, q_lons) / 1000.0

    if signed_from_center:
        # Proyección escalar aproximada sobre el vector director (start → end)
        dlat = end_lat - start_lat
        dlon = end_lon - start_lon
        denom = dlat * dlat + dlon * dlon
        frac_center = (
            ((center_lat - start_lat) * dlat + (center_lon - start_lon) * dlon) / denom
            if denom > 1e-12
            else 0.5
        )
        center_offset_km = float(np.clip(frac_center, 0.0, 1.0) * total_len_km)
        distances_km = raw_dist_km - center_offset_km
    else:
        distances_km = raw_dist_km

    lat_step = float(np.median(np.abs(np.diff(lats_arr)))) if len(lats_arr) > 1 else 0.001
    lon_step = float(np.median(np.abs(np.diff(lons_arr)))) if len(lons_arr) > 1 else 0.001
    lat_tol = 0.75 * lat_step
    lon_tol = 0.75 * lon_step

    samples: list[dict[str, Any]] = []
    paired_h: list[float] = []
    paired_v: list[float] = []

    for i in range(n_samples):
        qlat = float(q_lats[i])
        qlon = float(q_lons[i])
        ri = int(np.argmin(np.abs(lats_arr - qlat)))
        ci = int(np.argmin(np.abs(lons_arr - qlon)))
        in_grid = (abs(lats_arr[ri] - qlat) <= lat_tol) and (abs(lons_arr[ci] - qlon) <= lon_tol)

        vel_v = _clean_float(vel_2d[ri, ci], 2) if in_grid else None
        cum_v = _clean_float(cum_2d[ri, ci], 2) if in_grid else None
        h_v = _clean_float(height_2d[ri, ci], 1) if (in_grid and height_2d is not None) else None
        coh_v = _clean_float(coh_2d[ri, ci], 3) if (in_grid and coh_2d is not None) else None

        if h_v is not None and vel_v is not None:
            paired_h.append(h_v)
            paired_v.append(vel_v)

        samples.append({
            "distance_km": round(float(distances_km[i]), 3),
            "lat": round(qlat, 5),
            "lon": round(qlon, 5),
            "velocity_mm_yr": vel_v,
            "cumulative_mm": cum_v,
            "height_m": h_v,
            "coherence": coh_v,
        })

    elev_vel_corr: Optional[float] = None
    if len(paired_h) >= 5:
        h_arr = np.asarray(paired_h, dtype=np.float64)
        v_arr = np.asarray(paired_v, dtype=np.float64)
        h_std = float(np.std(h_arr))
        v_std = float(np.std(v_arr))
        if h_std > 1e-6 and v_std > 1e-6:
            corr = float(np.corrcoef(h_arr, v_arr)[0, 1])
            elev_vel_corr = _clean_float(corr, 3)

    return {
        "total_length_km": round(total_len_km, 2),
        "start": {"lat": round(float(start_lat), 5), "lon": round(float(start_lon), 5)},
        "end": {"lat": round(float(end_lat), 5), "lon": round(float(end_lon), 5)},
        "elevation_velocity_corr": elev_vel_corr,
        "has_elevation": any(s["height_m"] is not None for s in samples),
        "samples": samples,
    }


# ---------------------------------------------------------------------------
# 2. Cargador cacheado de cubos Parquet y consultas del Observatorio
# ---------------------------------------------------------------------------

@dataclass
class VolcanoCube:
    volcano: str
    lats: np.ndarray              # 1D ascendente (H,)
    lons: np.ndarray              # 1D ascendente (W,)
    dates: list[str]              # T fechas ISO YYYY-MM-DD
    t_yr: np.ndarray              # (T,) años decimales desde dates[0]
    disp_los: np.ndarray          # (T, H, W) mm en LOS (empalmado entre años)
    year_boundaries: list[dict[str, Any]]
    height_m: Optional[np.ndarray]          # (H, W) o None
    temporal_coherence: Optional[np.ndarray] # (H, W) o None
    incidence_deg: Optional[np.ndarray]      # (H, W) o None
    coherence_source: str
    vel_full_los: np.ndarray      # (H, W)
    vel_full_std_los: np.ndarray  # (H, W)
    cum_full_los: np.ndarray      # (H, W)


_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[tuple[tuple[str, int], ...], VolcanoCube]] = {}


def clear_analytics_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _snap_coords_to_grid(vals: np.ndarray, grid_1d: np.ndarray, max_tol: float) -> np.ndarray:
    """Asocia coordenadas arbitrarias al índice más cercano en un eje 1D ordenado ascendente."""
    idx = np.searchsorted(grid_1d, vals)
    idx_left = np.clip(idx - 1, 0, len(grid_1d) - 1)
    idx_right = np.clip(idx, 0, len(grid_1d) - 1)
    d_left = np.abs(grid_1d[idx_left] - vals)
    d_right = np.abs(grid_1d[idx_right] - vals)
    best_idx = np.where(d_left <= d_right, idx_left, idx_right)
    best_dist = np.minimum(d_left, d_right)
    return np.where(best_dist <= max_tol, best_idx, -1)


def _parquet_signature(volcano: str) -> tuple[tuple[str, int], ...]:
    from utils.timeseries_parquet import aux_parquet_path, list_available_years, parquet_path

    sig: list[tuple[str, int]] = []
    for yr in list_available_years(volcano):
        p = parquet_path(volcano, yr)
        if p.exists():
            sig.append((p.name, p.stat().st_mtime_ns))
    aux_p = aux_parquet_path(volcano)
    if aux_p.exists():
        sig.append((aux_p.name, aux_p.stat().st_mtime_ns))
    return tuple(sig)


def _map_aux_dataframe_to_grid(
    aux_df: Any,
    lats_1d: np.ndarray,
    lons_1d: np.ndarray,
    lat_tol: float,
    lon_tol: float,
) -> tuple[Optional[np.ndarray], Optional[np.ndarray], Optional[np.ndarray], str]:
    H, W = len(lats_1d), len(lons_1d)
    height_2d = np.full((H, W), np.nan, dtype=np.float32)
    coh_2d = np.full((H, W), np.nan, dtype=np.float32)
    inc_2d = np.full((H, W), np.nan, dtype=np.float32)

    r_idx = _snap_coords_to_grid(aux_df["lat"].to_numpy(dtype=np.float64), lats_1d, lat_tol)
    c_idx = _snap_coords_to_grid(aux_df["lon"].to_numpy(dtype=np.float64), lons_1d, lon_tol)
    valid = (r_idx >= 0) & (c_idx >= 0)

    if np.any(valid):
        if "height_m" in aux_df.columns:
            height_2d[r_idx[valid], c_idx[valid]] = aux_df["height_m"].to_numpy(dtype=np.float32)[valid]
        if "temporal_coherence" in aux_df.columns:
            coh_2d[r_idx[valid], c_idx[valid]] = aux_df["temporal_coherence"].to_numpy(dtype=np.float32)[valid]
        if "incidence_angle_deg" in aux_df.columns:
            inc_2d[r_idx[valid], c_idx[valid]] = aux_df["incidence_angle_deg"].to_numpy(dtype=np.float32)[valid]

    has_h = bool(np.any(np.isfinite(height_2d)))
    has_c = bool(np.any(np.isfinite(coh_2d)))
    has_i = bool(np.any(np.isfinite(inc_2d)))
    coh_src = "unavailable"
    if has_c and "coherence_source" in aux_df.columns and not aux_df.empty:
        coh_src = str(aux_df["coherence_source"].iloc[0])

    return (
        height_2d if has_h else None,
        coh_2d if has_c else None,
        inc_2d if has_i else None,
        coh_src,
    )


def get_volcano_cube(volcano: str, ensure_aux: bool = True) -> VolcanoCube:
    """
    Carga y cachea el cubo espacio-temporal completo (2024–presente) de un volcán,
    empalmado píxel por píxel y enriquecido con capas Fase 2 cuando estén disponibles.
    """
    if volcano not in VOLCANO_METADATA:
        raise KeyError(f"Volcán '{volcano}' no reconocido.")

    sig = _parquet_signature(volcano)
    with _CACHE_LOCK:
        cached = _CACHE.get(volcano)
        if cached is not None and cached[0] == sig:
            return cached[1]

    import pandas as pd
    from utils.timeseries_parquet import (
        list_available_years,
        load_aux_layers,
        load_timeseries,
        save_aux_layers_from_shared_zips,
    )

    years = sorted(list_available_years(volcano))
    if not years:
        raise FileNotFoundError(f"No hay archivos Parquet disponibles para '{volcano}'.")

    loaded_years: list[tuple[int, pd.DataFrame]] = []
    for yr in years:
        df = load_timeseries(volcano, yr)
        if df is not None and not df.empty:
            loaded_years.append((yr, df))

    if not loaded_years:
        raise FileNotFoundError(f"No se pudieron cargar series temporales para '{volcano}'.")

    # Usar las coordenadas únicas del año más reciente como malla canónica ordenada ascendente
    _, ref_df = loaded_years[-1]
    lats_1d = np.sort(np.unique(np.round(ref_df["lat"].to_numpy(dtype=np.float64), 6)))
    lons_1d = np.sort(np.unique(np.round(ref_df["lon"].to_numpy(dtype=np.float64), 6)))

    lat_step = float(np.median(np.diff(lats_1d))) if len(lats_1d) > 1 else 0.00075
    lon_step = float(np.median(np.diff(lons_1d))) if len(lons_1d) > 1 else 0.00075
    lat_tol = 0.75 * lat_step
    lon_tol = 0.75 * lon_step
    H, W = len(lats_1d), len(lons_1d)

    yearly_cubes: list[tuple[int, list[str], np.ndarray]] = []
    for yr, df in loaded_years:
        dates_np = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d").to_numpy()
        unique_dates = sorted(set(dates_np.tolist()))
        date_to_idx = {d: i for i, d in enumerate(unique_dates)}
        t_idx = np.array([date_to_idx[d] for d in dates_np], dtype=np.int64)

        r_idx = _snap_coords_to_grid(df["lat"].to_numpy(dtype=np.float64), lats_1d, lat_tol)
        c_idx = _snap_coords_to_grid(df["lon"].to_numpy(dtype=np.float64), lons_1d, lon_tol)
        valid = (r_idx >= 0) & (c_idx >= 0)

        cube_y = np.full((len(unique_dates), H, W), np.nan, dtype=np.float32)
        cube_y[t_idx[valid], r_idx[valid], c_idx[valid]] = df["deformation"].to_numpy(dtype=np.float32)[valid]
        yearly_cubes.append((yr, unique_dates, cube_y))

    all_dates, disp_los, year_boundaries = stitch_yearly_cubes(yearly_cubes)
    t_yr = _dates_to_decimal_years(all_dates)

    # Capas auxiliares Fase 2 (DEM, coherencia, incidencia)
    aux_df = load_aux_layers(volcano)
    if aux_df is None and ensure_aux:
        try:
            created = save_aux_layers_from_shared_zips(volcano, lats_1d, lons_1d)
            if created is not None:
                aux_df = load_aux_layers(volcano)
                sig = _parquet_signature(volcano)
        except Exception as exc:
            logger.debug("[Analytics] Fallback ZIP para capas auxiliares no disponible: %s", exc)

    if aux_df is not None and not aux_df.empty:
        height_2d, coh_2d, inc_2d, coh_src = _map_aux_dataframe_to_grid(
            aux_df, lats_1d, lons_1d, lat_tol, lon_tol
        )
    else:
        height_2d, coh_2d, inc_2d, coh_src = None, None, None, "unavailable"

    vel_stats = compute_pixel_velocities(t_yr, disp_los)

    vcube = VolcanoCube(
        volcano=volcano,
        lats=lats_1d,
        lons=lons_1d,
        dates=all_dates,
        t_yr=t_yr,
        disp_los=disp_los,
        year_boundaries=year_boundaries,
        height_m=height_2d,
        temporal_coherence=coh_2d,
        incidence_deg=inc_2d,
        coherence_source=coh_src,
        vel_full_los=vel_stats["vel_mm_yr"],
        vel_full_std_los=vel_stats["vel_std_mm_yr"],
        cum_full_los=vel_stats["cum_mm"],
    )

    with _CACHE_LOCK:
        _CACHE[volcano] = (sig, vcube)
    return vcube


def _coherence_mask(cube: VolcanoCube, min_coherence: float) -> np.ndarray:
    H, W = len(cube.lats), len(cube.lons)
    if min_coherence <= 0.0 or cube.temporal_coherence is None:
        return np.ones((H, W), dtype=bool)
    return np.isfinite(cube.temporal_coherence) & (cube.temporal_coherence >= min_coherence)


def _period_slice(
    cube: VolcanoCube,
    period: str,
) -> tuple[list[str], np.ndarray, np.ndarray]:
    """Recorta el cubo al periodo ('all' o año YYYY) re-referenciando al inicio del subperiodo."""
    if not period or period == "all":
        return cube.dates, cube.t_yr, cube.disp_los

    try:
        target_year = int(period)
    except ValueError:
        raise ValueError(f"Periodo inválido '{period}'. Use 'all' o un año numérico como '2026'.")

    indices = [i for i, d in enumerate(cube.dates) if d.startswith(f"{target_year}-")]
    if not indices:
        raise ValueError(f"No hay adquisiciones disponibles para el año {target_year} en '{cube.volcano}'.")

    sub_dates = [cube.dates[i] for i in indices]
    sub_disp = cube.disp_los[indices].copy()
    first_v = _first_finite_per_pixel(sub_disp)
    first_filled = np.where(np.isfinite(first_v), first_v, 0.0).astype(np.float32)
    sub_disp = (sub_disp - first_filled[None, :, :]).astype(np.float32)
    sub_t = _dates_to_decimal_years(sub_dates)
    return sub_dates, sub_t, sub_disp


def _spatial_mask_by_mode(
    cube: VolcanoCube,
    coh_mask: np.ndarray,
    mode: str,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    radius_m: Optional[float] = None,
) -> tuple[np.ndarray, float, float, str]:
    """
    Construye la máscara espacial booleana (H, W) según el modo seleccionado:
    crater, mean, p95, p05 o pixel.
    """
    meta = VOLCANO_METADATA[cube.volcano]
    lon_2d, lat_2d = np.meshgrid(cube.lons, cube.lats)

    # Píxeles que además tienen al menos datos de deformación válidos
    has_data = np.any(np.isfinite(cube.disp_los), axis=0)
    eligible = coh_mask & has_data
    if not np.any(eligible):
        eligible = has_data

    if mode == "mean":
        return eligible, float(meta["lat"]), float(meta["lon"]), "Media del edificio volcánico"

    if mode in ("p95", "p05"):
        vel = np.where(eligible & np.isfinite(cube.vel_full_los), cube.vel_full_los, np.nan)
        valid_vels = vel[np.isfinite(vel)]
        if len(valid_vels) == 0:
            return eligible, float(meta["lat"]), float(meta["lon"]), "Sin píxeles válidos"
        if mode == "p95":
            thresh = float(np.percentile(valid_vels, 95))
            sel = eligible & (vel >= thresh)
            label = "Zona de máxima inflación (P95)"
        else:
            thresh = float(np.percentile(valid_vels, 5))
            sel = eligible & (vel <= thresh)
            label = "Zona de máxima subsidencia (P05)"
        if not np.any(sel):
            sel = eligible
        clat = float(np.mean(lat_2d[sel]))
        clon = float(np.mean(lon_2d[sel]))
        return sel, clat, clon, label

    # Modos circulares: "crater" o "pixel"
    if mode == "crater":
        target_lat = float(meta["lat"])
        target_lon = float(meta["lon"])
        r_m = float(radius_m) if radius_m is not None else 1000.0
        base_label = "Zona del cráter / caldera"
    elif mode == "pixel":
        target_lat = float(lat) if lat is not None else float(meta["lat"])
        target_lon = float(lon) if lon is not None else float(meta["lon"])
        r_m = float(radius_m) if radius_m is not None else 500.0
        base_label = f"Punto ({target_lat:.4f}, {target_lon:.4f})"
    else:
        raise ValueError(f"Modo no soportado: '{mode}'. Use crater, p95, p05, mean o pixel.")

    r_m = max(40.0, min(5000.0, r_m))
    dist_m = _haversine_m(target_lat, target_lon, lat_2d, lon_2d)

    if r_m <= 100.0:
        # Píxel individual más cercano dentro de eligible
        masked_dist = np.where(eligible, dist_m, np.inf)
        best_r, best_c = np.unravel_index(int(np.argmin(masked_dist)), masked_dist.shape)
        sel = np.zeros_like(eligible)
        sel[best_r, best_c] = True
        return sel, float(cube.lats[best_r]), float(cube.lons[best_c]), base_label

    sel = eligible & (dist_m <= r_m)
    if not np.any(sel):
        masked_dist = np.where(eligible, dist_m, np.inf)
        best_r, best_c = np.unravel_index(int(np.argmin(masked_dist)), masked_dist.shape)
        sel[best_r, best_c] = True
    return sel, target_lat, target_lon, base_label


def _extract_region_series(
    cube: VolcanoCube,
    disp_sub: np.ndarray,
    mask_2d: np.ndarray,
    projection: str = "los",
) -> tuple[np.ndarray, np.ndarray, np.ndarray, Optional[float], Optional[float], Optional[float]]:
    """
    Extrae (mean_t, p25_t, p75_t, mean_height_m, mean_coh, mean_inc_deg) de un recorte booleano (H, W).
    """
    n_pix = int(np.sum(mask_2d))
    T = disp_sub.shape[0]
    if n_pix == 0:
        nan_t = np.full(T, np.nan, dtype=np.float64)
        return nan_t, nan_t, nan_t, None, None, None

    inc_region: Optional[float] = None
    if cube.incidence_deg is not None:
        inc_vals = cube.incidence_deg[mask_2d]
        inc_vals = inc_vals[np.isfinite(inc_vals)]
        if len(inc_vals) > 0:
            inc_region = float(np.mean(inc_vals))

    # Extraemos matriz (T, n_pix)
    pts = disp_sub[:, mask_2d].astype(np.float64)
    if projection == "vertical":
        if cube.incidence_deg is not None:
            inc_pix = cube.incidence_deg[mask_2d]
            pts = apply_projection(pts, "vertical", inc_pix[None, :]).astype(np.float64)
        else:
            pts = apply_projection(pts, "vertical", None).astype(np.float64)

    mean_t = np.full(T, np.nan, dtype=np.float64)
    p25_t = np.full(T, np.nan, dtype=np.float64)
    p75_t = np.full(T, np.nan, dtype=np.float64)
    for ti in range(T):
        row = pts[ti]
        row = row[np.isfinite(row)]
        if len(row) > 0:
            mean_t[ti] = float(np.mean(row))
            if len(row) >= 3:
                p25_t[ti] = float(np.percentile(row, 25))
                p75_t[ti] = float(np.percentile(row, 75))
            else:
                p25_t[ti] = mean_t[ti]
                p75_t[ti] = mean_t[ti]

    h_mean = None
    if cube.height_m is not None:
        hv = cube.height_m[mask_2d]
        hv = hv[np.isfinite(hv)]
        if len(hv) > 0:
            h_mean = float(np.mean(hv))

    coh_mean = None
    if cube.temporal_coherence is not None:
        cv = cube.temporal_coherence[mask_2d]
        cv = cv[np.isfinite(cv)]
        if len(cv) > 0:
            coh_mean = float(np.mean(cv))

    return mean_t, p25_t, p75_t, h_mean, coh_mean, inc_region


# ---------------------------------------------------------------------------
# 3. Builders de endpoints públicos
# ---------------------------------------------------------------------------

def build_overview(
    projection: str = "los",
    min_coherence: float = 0.0,
) -> dict[str, Any]:
    """Resumen nacional de los 5 volcanes monitoreados para la portada y tarjetas."""
    volcano_cards: list[dict[str, Any]] = []
    max_epochs = 0
    latest_date: Optional[str] = None
    total_measurements = 0

    for volcano_id, meta in VOLCANO_METADATA.items():
        try:
            cube = get_volcano_cube(volcano_id)
        except Exception as exc:
            logger.warning("[Analytics] Volcán '%s' sin datos para overview: %s", volcano_id, exc)
            volcano_cards.append({
                "id": volcano_id,
                **meta,
                "has_data": False,
                "years_available": [],
                "n_epochs": 0,
                "last_date": None,
                "status": "estable",
            })
            continue

        coh_mask = _coherence_mask(cube, min_coherence)
        crater_mask, _, _, _ = _spatial_mask_by_mode(cube, coh_mask, "crater", radius_m=1000.0)
        mean_t, _, _, _, _, _ = _extract_region_series(cube, cube.disp_los, crater_mask, projection=projection)

        fit = fit_linear_seasonal(cube.t_yr, mean_t)
        trend_ch = compute_trend_change(cube.t_yr, mean_t)

        vel_map = apply_projection(cube.vel_full_los, projection, cube.incidence_deg)
        cum_map = apply_projection(cube.cum_full_los, projection, cube.incidence_deg)
        valid_map = coh_mask & np.isfinite(vel_map)
        valid_cum = coh_mask & np.isfinite(cum_map)
        p05_vel = _clean_float(np.percentile(vel_map[valid_map], 5), 2) if np.any(valid_map) else None
        p95_vel = _clean_float(np.percentile(vel_map[valid_map], 95), 2) if np.any(valid_map) else None

        valid_series = mean_t[np.isfinite(mean_t)]
        cum_crater = _clean_float(valid_series[-1] - valid_series[0], 2) if len(valid_series) >= 2 else None

        # Sparkline downsample a máx. 24 puntos para tarjetas
        finite_idx = np.flatnonzero(np.isfinite(mean_t))
        if len(finite_idx) > 24:
            pick = finite_idx[np.linspace(0, len(finite_idx) - 1, 24, dtype=int)]
        else:
            pick = finite_idx
        sparkline = [
            {"date": cube.dates[int(i)], "value": round(float(mean_t[int(i)]), 2)}
            for i in pick
        ]

        n_epochs = len(cube.dates)
        max_epochs = max(max_epochs, n_epochs)
        v_last = cube.dates[-1] if cube.dates else None
        if v_last and (latest_date is None or v_last > latest_date):
            latest_date = v_last

        total_measurements += int(np.sum(np.isfinite(cube.disp_los)))

        volcano_cards.append({
            "id": volcano_id,
            **meta,
            "has_data": True,
            "years_available": [yb["year"] for yb in cube.year_boundaries],
            "n_epochs": n_epochs,
            "grid_shape": [len(cube.lats), len(cube.lons)],
            "valid_pixels": int(np.sum(valid_map)),
            "total_pixels": int(len(cube.lats) * len(cube.lons)),
            "first_date": cube.dates[0] if cube.dates else None,
            "last_date": v_last,
            "crater_velocity_mm_yr": fit["velocity_mm_yr"],
            "crater_velocity_std_mm_yr": fit["velocity_std_mm_yr"],
            "crater_cumulative_mm": cum_crater,
            "recent_velocity_mm_yr": trend_ch["vel_recent_mm_yr"],
            "delta_rate_mm_yr": trend_ch["delta_rate_mm_yr"],
            "annual_amplitude_mm": fit["annual_amplitude_mm"],
            "residual_rmse_mm": fit["residual_rmse_mm"],
            "p05_velocity_mm_yr": p05_vel,
            "p95_velocity_mm_yr": p95_vel,
            "cum_p05_mm": _clean_float(np.percentile(cum_map[valid_cum], 5), 2) if np.any(valid_cum) else None,
            "cum_p95_mm": _clean_float(np.percentile(cum_map[valid_cum], 95), 2) if np.any(valid_cum) else None,
            "status": trend_ch["status"],
            "coherence_available": cube.temporal_coherence is not None,
            "coherence_source": cube.coherence_source,
            "height_available": cube.height_m is not None,
            "sparkline": sparkline,
        })

    return {
        "ok": True,
        "projection": projection,
        "min_coherence": min_coherence,
        "summary": {
            "volcanoes_active": sum(1 for v in volcano_cards if v.get("has_data")),
            "total_volcanoes": len(VOLCANO_METADATA),
            "max_epochs": max_epochs,
            "latest_date": latest_date,
            "total_measurements": total_measurements,
            "track": 128,
            "frame": 547,
            "orbit_direction": "DESCENDING",
        },
        "volcanoes": volcano_cards,
    }


def build_grid(
    volcano: str,
    metric: str = "velocity",
    period: str = "all",
    projection: str = "los",
    min_coherence: float = 0.0,
) -> dict[str, Any]:
    """
    Retorna la malla raster completa (~20,000 px) en formato row-major compacto
    con elevación DEM y coherencia Fase 2 para renderizado rápido en <canvas>.
    """
    if metric not in ("velocity", "cumulative"):
        raise ValueError(f"Métrica inválida '{metric}'. Use 'velocity' o 'cumulative'.")

    cube = get_volcano_cube(volcano)
    sub_dates, sub_t, sub_disp = _period_slice(cube, period)

    if period == "all":
        vel_los = cube.vel_full_los
        cum_los = cube.cum_full_los
    else:
        stats = compute_pixel_velocities(sub_t, sub_disp, min_epochs=3)
        vel_los = stats["vel_mm_yr"]
        cum_los = stats["cum_mm"]

    vel_proj = apply_projection(vel_los, projection, cube.incidence_deg)
    cum_proj = apply_projection(cum_los, projection, cube.incidence_deg)
    primary = vel_proj if metric == "velocity" else cum_proj

    has_data = np.isfinite(primary)
    coh_mask = _coherence_mask(cube, min_coherence)
    valid_mask = has_data & coh_mask

    values_masked = np.where(valid_mask, primary, np.nan)
    H, W = len(cube.lats), len(cube.lons)

    lat_step = float(np.median(np.diff(cube.lats))) if H > 1 else 0.00072
    lon_step = float(np.median(np.diff(cube.lons))) if W > 1 else 0.00073
    bounds = [
        [round(float(cube.lats[0] - lat_step / 2.0), 6), round(float(cube.lons[0] - lon_step / 2.0), 6)],
        [round(float(cube.lats[-1] + lat_step / 2.0), 6), round(float(cube.lons[-1] + lon_step / 2.0), 6)],
    ]

    valid_vals = values_masked[np.isfinite(values_masked)]
    if len(valid_vals) > 0:
        p02 = float(np.percentile(valid_vals, 2))
        p98 = float(np.percentile(valid_vals, 98))
        vmax_auto = max(abs(p02), abs(p98), 10.0)
        stats_summary = {
            "min": round(float(np.min(valid_vals)), 2),
            "p05": round(float(np.percentile(valid_vals, 5)), 2),
            "median": round(float(np.median(valid_vals)), 2),
            "p95": round(float(np.percentile(valid_vals, 95)), 2),
            "max": round(float(np.max(valid_vals)), 2),
            "vmax_suggested": round(vmax_auto, 1),
        }
    else:
        stats_summary = {
            "min": None,
            "p05": None,
            "median": None,
            "p95": None,
            "max": None,
            "vmax_suggested": 50.0,
        }

    # Nota: el canvas HTML coloca fila 0 ARRIBA (Norte), por eso ordenamos lats descendente en el payload
    val_top_to_bottom = np.round(values_masked[::-1], 2)
    h_top = np.round(cube.height_m[::-1], 1) if cube.height_m is not None else None
    c_top = np.round(cube.temporal_coherence[::-1], 3) if cube.temporal_coherence is not None else None

    values_list = [None if not np.isfinite(v) else float(v) for v in val_top_to_bottom.ravel()]
    height_list = (
        [None if not np.isfinite(v) else float(v) for v in h_top.ravel()]
        if h_top is not None
        else None
    )
    coh_list = (
        [None if not np.isfinite(v) else float(v) for v in c_top.ravel()]
        if c_top is not None
        else None
    )

    total_data_px = int(np.sum(has_data))
    kept_px = int(np.sum(valid_mask))
    valid_pct = round(100.0 * kept_px / total_data_px, 1) if total_data_px > 0 else 0.0

    return {
        "ok": True,
        "volcano": volcano,
        "meta": {
            **VOLCANO_METADATA[volcano],
            "years_available": [yb["year"] for yb in cube.year_boundaries],
        },
        "metric": metric,
        "unit": "mm/año" if metric == "velocity" else "mm",
        "period": period,
        "projection": projection,
        "min_coherence": min_coherence,
        "date_start": sub_dates[0],
        "date_end": sub_dates[-1],
        "n_epochs": len(sub_dates),
        "rows": H,
        "cols": W,
        "bounds": bounds,
        "lats_desc": [round(float(x), 6) for x in cube.lats[::-1]],
        "lons": [round(float(x), 6) for x in cube.lons],
        "values": values_list,
        "height_m": height_list,
        "coherence": coh_list,
        "coherence_available": cube.temporal_coherence is not None,
        "coherence_source": cube.coherence_source,
        "height_available": cube.height_m is not None,
        "incidence_available": cube.incidence_deg is not None,
        "valid_pixels": kept_px,
        "total_data_pixels": total_data_px,
        "valid_pixel_pct": valid_pct,
        "stats": stats_summary,
    }


def build_timeseries(
    volcano: str,
    mode: str = "crater",
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    radius_m: Optional[float] = None,
    ref_lat: Optional[float] = None,
    ref_lon: Optional[float] = None,
    ref_radius_m: Optional[float] = None,
    period: str = "all",
    projection: str = "los",
    min_coherence: float = 0.0,
) -> dict[str, Any]:
    """
    Construye la serie temporal descompuesta (observado + P25–P75 + tendencia lineal +
    estacionalidad + residuos ±2σ + anomalías) con soporte de modo diferencial (A − B).
    """
    cube = get_volcano_cube(volcano)
    sub_dates, sub_t, sub_disp = _period_slice(cube, period)
    coh_mask = _coherence_mask(cube, min_coherence)

    mask_a, center_lat, center_lon, label_a = _spatial_mask_by_mode(
        cube, coh_mask, mode, lat=lat, lon=lon, radius_m=radius_m
    )
    mean_a, p25_a, p75_a, h_a, coh_a, inc_a = _extract_region_series(
        cube, sub_disp, mask_a, projection=projection
    )

    differential = (ref_lat is not None and ref_lon is not None)
    ref_info: Optional[dict[str, Any]] = None
    if differential:
        r_ref_m = float(ref_radius_m) if ref_radius_m is not None else 500.0
        mask_b, b_lat, b_lon, _ = _spatial_mask_by_mode(
            cube, coh_mask, "pixel", lat=ref_lat, lon=ref_lon, radius_m=r_ref_m
        )
        mean_b, _, _, h_b, coh_b, _ = _extract_region_series(
            cube, sub_disp, mask_b, projection=projection
        )
        mean_y = mean_a - mean_b
        p25_y = p25_a - mean_b
        p75_y = p75_a - mean_b
        ref_info = {
            "lat": round(b_lat, 5),
            "lon": round(b_lon, 5),
            "radius_m": round(r_ref_m, 0),
            "n_pixels": int(np.sum(mask_b)),
            "height_m": _clean_float(h_b, 1),
            "coherence": _clean_float(coh_b, 3),
        }
    else:
        mean_y, p25_y, p75_y = mean_a, p25_a, p75_a

    # Re-centrar en el primer punto finito si hubo resta diferencial o hueco inicial
    finite_y = mean_y[np.isfinite(mean_y)]
    if len(finite_y) > 0 and differential:
        shift0 = float(finite_y[0])
        mean_y = mean_y - shift0
        p25_y = p25_y - shift0
        p75_y = p75_y - shift0

    fit = fit_linear_seasonal(sub_t, mean_y)
    trend_ch = compute_trend_change(sub_t, mean_y)

    finite_after = mean_y[np.isfinite(mean_y)]
    net_cum = _clean_float(finite_after[-1] - finite_after[0], 2) if len(finite_after) >= 2 else None
    anomaly_set = set(fit["anomaly_indices"])

    series: list[dict[str, Any]] = []
    for idx, d in enumerate(sub_dates):
        series.append({
            "date": d,
            "t_yr": round(float(sub_t[idx]), 4),
            "value": _clean_float(mean_y[idx], 3),
            "p25": _clean_float(p25_y[idx], 3),
            "p75": _clean_float(p75_y[idx], 3),
            "trend": fit["trend"][idx],
            "seasonal": fit["seasonal"][idx],
            "model": fit["model"][idx],
            "residual": fit["residuals"][idx],
            "is_anomaly": idx in anomaly_set,
        })

    events: list[dict[str, Any]] = [
        {"type": "year_boundary", "date": f"{yb['year']}-01-01", "label": str(yb["year"])}
        for yb in cube.year_boundaries[1:]
    ]
    if sub_dates and sub_dates[-1] >= CONSTELLATION_EVENT["start"] and sub_dates[0] <= CONSTELLATION_EVENT["end"]:
        events.append(CONSTELLATION_EVENT)

    return {
        "ok": True,
        "volcano": volcano,
        "meta": VOLCANO_METADATA[volcano],
        "mode": mode,
        "label": label_a,
        "period": period,
        "projection": projection,
        "min_coherence": min_coherence,
        "differential": differential,
        "selection": {
            "lat": round(center_lat, 5),
            "lon": round(center_lon, 5),
            "radius_m": round(float(radius_m) if radius_m is not None else (1000.0 if mode == "crater" else 500.0), 0),
            "n_pixels": int(np.sum(mask_a)),
            "height_m": _clean_float(h_a, 1),
            "coherence": _clean_float(coh_a, 3),
            "incidence_deg": _clean_float(inc_a, 2),
        },
        "reference": ref_info,
        "stats": {
            "velocity_mm_yr": fit["velocity_mm_yr"],
            "velocity_std_mm_yr": fit["velocity_std_mm_yr"],
            "cumulative_mm": net_cum,
            "r2": fit["r2"],
            "has_seasonal_fit": fit["has_seasonal_fit"],
            "annual_amplitude_mm": fit["annual_amplitude_mm"],
            "semiannual_amplitude_mm": fit["semiannual_amplitude_mm"],
            "residual_rmse_mm": fit["residual_rmse_mm"],
            "residual_sigma_mm": fit["residual_sigma_mm"],
            "n_anomalies": len(anomaly_set),
            "n_epochs": len(sub_dates),
            "date_start": sub_dates[0],
            "date_end": sub_dates[-1],
            **trend_ch,
        },
        "events": events,
        "series": series,
    }


def build_transect(
    volcano: str,
    orientation: str = "we",
    start_lat: Optional[float] = None,
    start_lon: Optional[float] = None,
    end_lat: Optional[float] = None,
    end_lon: Optional[float] = None,
    period: str = "all",
    projection: str = "los",
    min_coherence: float = 0.0,
) -> dict[str, Any]:
    """Construye el perfil espacial (O–E, N–S o trazo personalizado) del volcán."""
    if orientation not in ("we", "ns", "custom"):
        raise ValueError(f"Orientación inválida '{orientation}'. Use 'we', 'ns' o 'custom'.")

    cube = get_volcano_cube(volcano)
    meta = VOLCANO_METADATA[volcano]
    sub_dates, sub_t, sub_disp = _period_slice(cube, period)

    if period == "all":
        vel_los = cube.vel_full_los
        cum_los = cube.cum_full_los
    else:
        stats = compute_pixel_velocities(sub_t, sub_disp, min_epochs=3)
        vel_los = stats["vel_mm_yr"]
        cum_los = stats["cum_mm"]

    vel_proj = apply_projection(vel_los, projection, cube.incidence_deg)
    cum_proj = apply_projection(cum_los, projection, cube.incidence_deg)

    coh_mask = _coherence_mask(cube, min_coherence)
    vel_masked = np.where(coh_mask, vel_proj, np.nan)
    cum_masked = np.where(coh_mask, cum_proj, np.nan)

    c_lat = float(meta["lat"])
    c_lon = float(meta["lon"])
    lat_min, lon_min, lat_max, lon_max = [float(x) for x in meta["bbox"]]

    if orientation == "we":
        s_lat, s_lon = c_lat, float(cube.lons[0])
        e_lat, e_lon = c_lat, float(cube.lons[-1])
        signed = True
    elif orientation == "ns":
        s_lat, s_lon = float(cube.lats[-1]), c_lon
        e_lat, e_lon = float(cube.lats[0]), c_lon
        signed = True
    else:
        s_lat = float(start_lat) if start_lat is not None else c_lat
        s_lon = float(start_lon) if start_lon is not None else lon_min
        e_lat = float(end_lat) if end_lat is not None else c_lat
        e_lon = float(end_lon) if end_lon is not None else lon_max
        signed = False

    profile = extract_transect_profile(
        lats=cube.lats,
        lons=cube.lons,
        vel_2d=vel_masked,
        cum_2d=cum_masked,
        height_2d=cube.height_m,
        coh_2d=cube.temporal_coherence,
        start_lat=s_lat,
        start_lon=s_lon,
        end_lat=e_lat,
        end_lon=e_lon,
        center_lat=c_lat,
        center_lon=c_lon,
        n_samples=80,
        signed_from_center=signed,
    )

    return {
        "ok": True,
        "volcano": volcano,
        "orientation": orientation,
        "signed_from_center": signed,
        "period": period,
        "projection": projection,
        "min_coherence": min_coherence,
        "date_start": sub_dates[0],
        "date_end": sub_dates[-1],
        **profile,
    }


def build_comparison(
    volcanoes: Optional[list[str]] = None,
    mode: str = "crater",
    projection: str = "los",
    min_coherence: float = 0.0,
) -> dict[str, Any]:
    """Genera la superposición de series y tabla comparativa multi-volcán."""
    selected = volcanoes or list(VOLCANO_METADATA.keys())
    unknown = [v for v in selected if v not in VOLCANO_METADATA]
    if unknown:
        raise ValueError(f"Volcanes desconocidos: {unknown}")

    per_volcano_series: dict[str, dict[str, Optional[float]]] = {}
    all_dates_set: set[str] = set()
    rows: list[dict[str, Any]] = []

    for vid in selected:
        try:
            ts = build_timeseries(
                volcano=vid,
                mode=mode,
                projection=projection,
                min_coherence=min_coherence,
            )
        except Exception as exc:
            logger.warning("[Analytics] Omitiendo '%s' en comparativa: %s", vid, exc)
            continue

        s_map: dict[str, Optional[float]] = {}
        for pt in ts["series"]:
            s_map[pt["date"]] = pt["value"]
            all_dates_set.add(pt["date"])
        per_volcano_series[vid] = s_map

        st = ts["stats"]
        rows.append({
            "id": vid,
            "name": VOLCANO_METADATA[vid]["name"],
            "short_name": VOLCANO_METADATA[vid]["short_name"],
            "summit_elevation_m": VOLCANO_METADATA[vid]["summit_elevation_m"],
            "velocity_mm_yr": st["velocity_mm_yr"],
            "velocity_std_mm_yr": st["velocity_std_mm_yr"],
            "cumulative_mm": st["cumulative_mm"],
            "vel_historical_mm_yr": st["vel_historical_mm_yr"],
            "vel_recent_mm_yr": st["vel_recent_mm_yr"],
            "delta_rate_mm_yr": st["delta_rate_mm_yr"],
            "annual_amplitude_mm": st["annual_amplitude_mm"],
            "residual_rmse_mm": st["residual_rmse_mm"],
            "r2": st["r2"],
            "status": st["status"],
            "n_epochs": st["n_epochs"],
            "last_date": st["date_end"],
        })

    timeline = []
    for d in sorted(all_dates_set):
        entry: dict[str, Any] = {"date": d}
        for vid, s_map in per_volcano_series.items():
            entry[vid] = s_map.get(d)
        timeline.append(entry)

    return {
        "ok": True,
        "mode": mode,
        "projection": projection,
        "min_coherence": min_coherence,
        "volcanoes": [r["id"] for r in rows],
        "rows": rows,
        "timeline": timeline,
        "events": [
            {"type": "year_boundary", "date": "2025-01-01", "label": "2025"},
            {"type": "year_boundary", "date": "2026-01-01", "label": "2026"},
            CONSTELLATION_EVENT,
        ],
    }


def build_export_csv(
    volcano: str,
    mode: str = "crater",
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    radius_m: Optional[float] = None,
    ref_lat: Optional[float] = None,
    ref_lon: Optional[float] = None,
    ref_radius_m: Optional[float] = None,
    period: str = "all",
    projection: str = "los",
    min_coherence: float = 0.0,
) -> tuple[str, str]:
    """Exporta la serie temporal seleccionada como CSV con encabezados de metadatos."""
    ts = build_timeseries(
        volcano=volcano,
        mode=mode,
        lat=lat,
        lon=lon,
        radius_m=radius_m,
        ref_lat=ref_lat,
        ref_lon=ref_lon,
        ref_radius_m=ref_radius_m,
        period=period,
        projection=projection,
        min_coherence=min_coherence,
    )
    unit = "mm"
    lines = [
        f"# GeoDesk SV — Observatorio InSAR Volcanico (Universidad de El Salvador)",
        f"# Volcan: {ts['meta']['name']} ({volcano})",
        f"# Track/Frame: T{ts['meta']['track']} F{ts['meta']['frame']} DESCENDING",
        f"# Seleccion: {ts['label']} ({ts['selection']['lat']}, {ts['selection']['lon']}) radio={ts['selection']['radius_m']}m n_px={ts['selection']['n_pixels']}",
        f"# Proyeccion: {projection.upper()} | Coherencia min: {min_coherence} | Diferencial: {ts['differential']}",
        f"# Velocidad ({unit}/yr): {ts['stats']['velocity_mm_yr']} +/- {ts['stats']['velocity_std_mm_yr']} | Acumulado neto ({unit}): {ts['stats']['cumulative_mm']}",
        "date,t_yr,deformation_mm,p25_mm,p75_mm,trend_mm,seasonal_mm,model_mm,residual_mm,is_anomaly",
    ]
    for pt in ts["series"]:
        vals = [
            pt["date"],
            str(pt["t_yr"]),
            "" if pt["value"] is None else str(pt["value"]),
            "" if pt["p25"] is None else str(pt["p25"]),
            "" if pt["p75"] is None else str(pt["p75"]),
            "" if pt["trend"] is None else str(pt["trend"]),
            "" if pt["seasonal"] is None else str(pt["seasonal"]),
            "" if pt["model"] is None else str(pt["model"]),
            "" if pt["residual"] is None else str(pt["residual"]),
            "1" if pt["is_anomaly"] else "0",
        ]
        lines.append(",".join(vals))

    filename = f"geodesk_{volcano}_{mode}_{projection}_{period}.csv"
    return filename, "\n".join(lines) + "\n"


def build_export_geojson(
    volcano: str,
    period: str = "all",
    projection: str = "los",
    min_coherence: float = 0.0,
) -> tuple[str, dict[str, Any]]:
    """Exporta la malla de velocidades, acumulado y capas Fase 2 en formato GeoJSON (RFC 7946)."""
    cube = get_volcano_cube(volcano)
    sub_dates, sub_t, sub_disp = _period_slice(cube, period)

    if period == "all":
        vel_los = cube.vel_full_los
        vel_std_los = cube.vel_full_std_los
        cum_los = cube.cum_full_los
    else:
        stats = compute_pixel_velocities(sub_t, sub_disp, min_epochs=3)
        vel_los = stats["vel_mm_yr"]
        vel_std_los = stats["vel_std_mm_yr"]
        cum_los = stats["cum_mm"]

    vel_proj = apply_projection(vel_los, projection, cube.incidence_deg)
    vel_std_proj = apply_projection(vel_std_los, projection, cube.incidence_deg)
    cum_proj = apply_projection(cum_los, projection, cube.incidence_deg)

    coh_mask = _coherence_mask(cube, min_coherence)
    valid_mask = np.isfinite(vel_proj) & coh_mask
    rs, cs = np.where(valid_mask)

    features: list[dict[str, Any]] = []
    for r, c in zip(rs.tolist(), cs.tolist()):
        props: dict[str, Any] = {
            "velocity_mm_yr": _clean_float(vel_proj[r, c], 2),
            "velocity_std_mm_yr": _clean_float(vel_std_proj[r, c], 2),
            "cumulative_mm": _clean_float(cum_proj[r, c], 2),
            "projection": projection,
        }
        if cube.height_m is not None and np.isfinite(cube.height_m[r, c]):
            props["height_m"] = round(float(cube.height_m[r, c]), 1)
        if cube.temporal_coherence is not None and np.isfinite(cube.temporal_coherence[r, c]):
            props["coherence"] = round(float(cube.temporal_coherence[r, c]), 3)
        if cube.incidence_deg is not None and np.isfinite(cube.incidence_deg[r, c]):
            props["incidence_deg"] = round(float(cube.incidence_deg[r, c]), 2)

        features.append({
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [round(float(cube.lons[c]), 6), round(float(cube.lats[r]), 6)],
            },
            "properties": props,
        })

    geojson = {
        "type": "FeatureCollection",
        "name": f"geodesk_{volcano}_{projection}_{period}",
        "metadata": {
            "volcano": volcano,
            "name": VOLCANO_METADATA[volcano]["name"],
            "projection": projection,
            "period": period,
            "min_coherence": min_coherence,
            "date_start": sub_dates[0],
            "date_end": sub_dates[-1],
            "n_epochs": len(sub_dates),
            "n_features": len(features),
        },
        "features": features,
    }
    filename = f"geodesk_{volcano}_{projection}_{period}.geojson"
    return filename, geojson
