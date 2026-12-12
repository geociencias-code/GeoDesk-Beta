import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

BASE_DIR      = Path(__file__).resolve().parent.parent
PARQUET_DIR   = BASE_DIR / "mintpy_results" / "timeseries_parquet"

_AUX_LOCKS_GUARD = threading.Lock()
_AUX_LOCKS: dict[str, threading.Lock] = {}


def _get_aux_lock(volcano: str) -> threading.Lock:
    with _AUX_LOCKS_GUARD:
        lock = _AUX_LOCKS.get(volcano)
        if lock is None:
            lock = threading.Lock()
            _AUX_LOCKS[volcano] = lock
        return lock


def _ensure_parquet_dir() -> Path:
    PARQUET_DIR.mkdir(parents=True, exist_ok=True)
    return PARQUET_DIR

VOLCANOES: dict[str, dict] = {
    "santa_ana": {
        "name":               "Volcán de Santa Ana (Ilamatepec)",
        "short_name":         "Santa Ana",
        "lat":                13.8533,
        "lon":                -89.6300,
        "bbox":               [13.80, -89.68, 13.90, -89.58],   # [lat_min, lon_min, lat_max, lon_max]
        "track":              128,
        "frame":              547,
        "summit_elevation_m": 2381,
        "region":             "Santa Ana / Sonsonate",
        "volcano_type":       "Estratovolcán",
        "default_ref_lat":    13.812,
        "default_ref_lon":    -89.668,
        "polygon":            "POLYGON((-89.68 13.80, -89.58 13.80, -89.58 13.90, -89.68 13.90, -89.68 13.80))",
    },
    "san_salvador": {
        "name":               "Volcán de San Salvador (Quezaltepeque)",
        "short_name":         "San Salvador",
        "lat":                13.7342,
        "lon":                -89.2847,
        "bbox":               [13.68, -89.34, 13.78, -89.23],
        "track":              128,
        "frame":              547,
        "summit_elevation_m": 1893,
        "region":             "San Salvador / La Libertad",
        "volcano_type":       "Estratovolcán complejo",
        "default_ref_lat":    13.692,
        "default_ref_lon":    -89.328,
        "polygon":            "POLYGON((-89.34 13.68, -89.23 13.68, -89.23 13.78, -89.34 13.78, -89.34 13.68))",
    },
    "san_miguel": {
        "name":               "Volcán de San Miguel (Chaparrastique)",
        "short_name":         "San Miguel",
        "lat":                13.4331,
        "lon":                -88.2694,
        "bbox":               [13.38, -88.32, 13.48, -88.21],
        "track":              128,
        "frame":              547,
        "summit_elevation_m": 2130,
        "region":             "San Miguel",
        "volcano_type":       "Estratovolcán",
        "default_ref_lat":    13.392,
        "default_ref_lon":    -88.308,
        "polygon":            "POLYGON((-88.32 13.38, -88.21 13.38, -88.21 13.48, -88.32 13.48, -88.32 13.38))",
    },
    "san_vicente": {
        "name":               "Volcán de San Vicente (Chinchontepec)",
        "short_name":         "San Vicente",
        "lat":                13.5961,
        "lon":                -88.8378,
        "bbox":               [13.54, -88.89, 13.65, -88.78],
        "track":              128,
        "frame":              547,
        "summit_elevation_m": 2182,
        "region":             "San Vicente / La Paz",
        "volcano_type":       "Estratovolcán doble",
        "default_ref_lat":    13.552,
        "default_ref_lon":    -88.878,
        "polygon":            "POLYGON((-88.89 13.54, -88.78 13.54, -88.78 13.65, -88.89 13.65, -88.89 13.54))",
    },
    "ilopango": {
        "name":               "Caldera de Ilopango",
        "short_name":         "Ilopango",
        "lat":                13.6717,
        "lon":                -89.0533,
        "bbox":               [13.62, -89.11, 13.72, -89.00],
        "track":              128,
        "frame":              547,
        "summit_elevation_m": 440,
        "region":             "San Salvador / Cuscatlán / La Paz",
        "volcano_type":       "Caldera volcánica",
        "default_ref_lat":    13.632,
        "default_ref_lon":    -89.098,
        "polygon":            "POLYGON((-89.11 13.62, -89.00 13.62, -89.00 13.72, -89.11 13.72, -89.11 13.62))",
    },
}


def _parquet_path(volcano: str, year: int) -> Path:
    """Retorna la ruta canónica del archivo Parquet para un volcán y año dados."""
    return _ensure_parquet_dir() / f"timeseries_{volcano}_{year}.parquet"


# Alias público para uso externo (ej. routes/admin.py)
def parquet_path(volcano: str, year: int) -> Path:
    """Retorna la ruta canónica del archivo Parquet para un volcán y año dados."""
    return _parquet_path(volcano, year)


def save_timeseries(
    df: pd.DataFrame,
    volcano: str,
    year: int,
    overwrite: bool = False,
) -> Path:
    """
    Guarda la serie temporal de un año procesado en formato Parquet.

    Args:
        df:        DataFrame con columnas: lat, lon, date, deformation, volcano, year.
        volcano:   Identificador del volcán (ej. "santa_ana", "national").
        year:      Año de la pila de procesamiento.
        overwrite: Si True, sobreescribe el archivo si ya existe.

    Returns:
        Path al archivo Parquet guardado.

    Raises:
        FileExistsError: Si el archivo ya existe y overwrite=False.
        ValueError:      Si el DataFrame no tiene las columnas requeridas.
    """
    required = {"lat", "lon", "date", "deformation"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(
            f"El DataFrame no tiene las columnas requeridas: {missing}"
        )

    path = _parquet_path(volcano, year)
    if path.exists() and not overwrite:
        raise FileExistsError(
            f"Ya existe una serie para '{volcano}' año {year}: {path}. "
            "Use overwrite=True para sobreescribir."
        )

    df = df.copy()
    df["date"]        = pd.to_datetime(df["date"])
    df["deformation"] = df["deformation"].astype(np.float64)
    df["lat"]         = df["lat"].astype(np.float64)
    df["lon"]         = df["lon"].astype(np.float64)
    df["volcano"]     = volcano
    df["year"]        = np.int16(year)

    df.to_parquet(path, engine="pyarrow", index=False, compression="snappy")
    size_mb = path.stat().st_size / (1024 ** 2)
    logger.info(
        "[Parquet] Serie guardada: %s (%d filas, %.2f MB)",
        path.name, len(df), size_mb,
    )
    return path


def load_timeseries(volcano: str, year: int) -> Optional[pd.DataFrame]:
    """
    Carga la serie temporal de un volcán y año desde el archivo Parquet.

    Returns:
        DataFrame o None si el archivo no existe.
    """
    path = _parquet_path(volcano, year)
    if not path.exists():
        logger.warning("[Parquet] No existe serie para '%s' año %d", volcano, year)
        return None
    df = pd.read_parquet(path, engine="pyarrow")
    df["date"] = pd.to_datetime(df["date"])
    return df


def get_year_end_offset(volcano: str, year: int) -> Optional[float]:
    """
    Retorna el valor de deformación acumulada en la ÚLTIMA fecha del año dado.
    Este valor se usa como offset para encadenar el año siguiente.

    La operación de concatenación es:
        D_total(t_siguiente) = offset + D_relativo_siguiente(t)

    Returns:
        Float en mm del último valor de deformación, o None si no hay datos.
    """
    df = load_timeseries(volcano, year)
    if df is None or df.empty:
        return None

    last_date = df["date"].max()
    last_rows = df[df["date"] == last_date]

    if last_rows.empty:
        return None

    # Promedio espacial de la deformación en la última fecha
    offset = float(last_rows["deformation"].mean())
    logger.info(
        "[Parquet] Offset final '%s' año %d (fecha %s): %.3f mm",
        volcano, year, last_date.strftime("%Y-%m-%d"), offset,
    )
    return offset


def get_parquet_latest_date(volcano: str, year: int) -> Optional[datetime]:
    """Retorna la fecha máxima registrada en el archivo Parquet sin cargarlo completo."""
    path = _parquet_path(volcano, year)
    if not path.exists():
        return None

    max_val = None
    try:
        import pyarrow.parquet as pq

        table = pq.read_table(path, columns=["date"])
        if table.num_rows > 0:
            vals = [v for v in table.column("date").to_pylist() if v is not None]
            if vals:
                max_val = max(vals)
    except Exception:
        try:
            df = pd.read_parquet(path, columns=["date"])
            if not df.empty and "date" in df.columns:
                max_val = df["date"].max()
        except Exception as exc:
            logger.warning("[Parquet] Error leyendo fecha máxima de %s: %s", path.name, exc)
            return None

    if max_val is None:
        return None
    ts = pd.Timestamp(max_val)
    if pd.isna(ts):
        return None
    dt = ts.to_pydatetime()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def concatenate_timeseries(
    volcano: str,
    years: list[int],
    new_year_df: Optional[pd.DataFrame] = None,
) -> pd.DataFrame:
    """
    Concatena las series temporales de múltiples años en una serie continua.

    Aplica el offset acumulado año tras año para mantener la continuidad
    matemática de la deformación en la gráfica de la interfaz web.

    Algoritmo:
        - Para el primer año: usar valores tal como están.
        - Para cada año siguiente: sumar el offset final del año anterior.

    Args:
        volcano:     Identificador del volcán.
        years:       Lista de años históricos ya purgados (ej. [2024, 2025]).
                     Deben estar en orden cronológico ascendente.
        new_year_df: DataFrame del año en curso (aún no purgado, opcional).
                     Si se provee, se concatena al final con el offset aplicado.

    Returns:
        DataFrame concatenado con todos los años, con la deformación ajustada
        por offset para continuidad.

    Raises:
        ValueError: Si no se encuentra ningún año disponible.
    """
    all_dfs: list[pd.DataFrame] = []
    cumulative_offset: float = 0.0

    sorted_years = sorted(years)

    for i, year in enumerate(sorted_years):
        df = load_timeseries(volcano, year)
        if df is None:
            logger.warning(
                "[Parquet] Año %d no encontrado para '%s', saltando.", year, volcano
            )
            continue

        if i == 0:
            # Primer año: sin ajuste
            all_dfs.append(df.copy())
        else:
            # Años siguientes: aplicar offset acumulado
            df_adjusted = df.copy()
            df_adjusted["deformation"] = df_adjusted["deformation"] + cumulative_offset
            all_dfs.append(df_adjusted)

        # Actualizar offset acumulado con el valor final de este año
        year_end = get_year_end_offset(volcano, year)
        if year_end is not None:
            cumulative_offset += year_end

    # Concatenar el año en curso (no purgado) si se provee
    if new_year_df is not None and not new_year_df.empty:
        new_df = new_year_df.copy()
        new_df["date"]        = pd.to_datetime(new_df["date"])
        new_df["deformation"] = new_df["deformation"] + cumulative_offset
        new_df["volcano"]     = volcano
        all_dfs.append(new_df)

    if not all_dfs:
        raise ValueError(
            f"No se encontraron datos disponibles para el volcán '{volcano}' "
            f"en los años: {years}."
        )

    result = pd.concat(all_dfs, ignore_index=True)
    result = result.sort_values(["date", "lat", "lon"]).reset_index(drop=True)

    logger.info(
        "[Parquet] Serie concatenada '%s': %d años, %d filas, "
        "rango %s → %s",
        volcano,
        len(all_dfs),
        len(result),
        result["date"].min().strftime("%Y-%m-%d"),
        result["date"].max().strftime("%Y-%m-%d"),
    )
    return result


def list_available_years(volcano: str) -> list[int]:
    """
    Retorna la lista de años disponibles en Parquet para un volcán dado,
    ordenados cronológicamente.
    """
    parquet_dir = _ensure_parquet_dir()
    pattern = f"timeseries_{volcano}_*.parquet"
    files = sorted(parquet_dir.glob(pattern))
    years = []
    for f in files:
        # Extraer el año del nombre: timeseries_santa_ana_2024.parquet → 2024
        try:
            year = int(f.stem.split("_")[-1])
            years.append(year)
        except ValueError:
            continue
    return years


def list_all_available() -> dict[str, list[int]]:
    """
    Retorna un diccionario {volcán: [años disponibles]} para todos los volcanes.
    Útil para el endpoint de la API que informa al frontend qué datos existen.
    """
    result = {}
    for volcano_key in list(VOLCANOES.keys()) + ["national"]:
        years = list_available_years(volcano_key)
        if years:
            result[volcano_key] = years
    return result


# Exportación desde MintPy → Parquet
def save_from_mintpy_timeseries_h5(
    h5_path: Path,
    volcano: str,
    year: int,
    lat_min: float,
    lat_max: float,
    lon_min: float,
    lon_max: float,
    overwrite: bool = False,
) -> Path:
    """
    Extrae la serie temporal de un archivo timeseries.h5 de MintPy y la guarda
    en formato Parquet, recortando a la zona del volcán especificado.

    Args:
        h5_path:   Ruta al archivo timeseries.h5 generado por MintPy.
        volcano:   Identificador del volcán (ej. "santa_ana").
        year:      Año de la pila de procesamiento.
        lat_min / lat_max / lon_min / lon_max: Bounding box del área de recorte.
        overwrite: Si True, sobreescribe el Parquet si ya existe.

    Returns:
        Path al archivo Parquet generado.
    """
    try:
        import h5py
    except ImportError:
        raise ImportError("h5py es necesario para leer archivos timeseries.h5 de MintPy.")

    logger.info(
        "[Parquet] Extrayendo timeseries.h5 → Parquet para '%s' año %d...",
        volcano, year,
    )

    with h5py.File(h5_path, "r") as f:
        if "timeseries" not in f or "date" not in f:
            raise ValueError(
                f"El archivo {h5_path.name} no contiene los datasets "
                "'timeseries' y 'date' requeridos."
            )

        dates = [
            datetime.strptime(d.decode("utf-8"), "%Y%m%d").replace(tzinfo=timezone.utc)
            for d in f["date"][:]
        ]

        # Leer coordenadas geográficas desde los atributos del HDF5
        attrs = dict(f["timeseries"].attrs)
        n_rows = f["timeseries"].shape[1]
        n_cols = f["timeseries"].shape[2]

        # Reconstruir malla lat/lon desde los metadatos de MintPy
        lat_first  = float(attrs.get("Y_FIRST",   lat_max))
        lon_first  = float(attrs.get("X_FIRST",   lon_min))
        lat_step   = float(attrs.get("Y_STEP",    (lat_min - lat_max) / n_rows))
        lon_step   = float(attrs.get("X_STEP",    (lon_max - lon_min) / n_cols))

        lats = lat_first + np.arange(n_rows) * lat_step
        lons = lon_first + np.arange(n_cols) * lon_step

        # Máscara de recorte al bounding box del volcán
        lat_mask = (lats >= lat_min) & (lats <= lat_max)
        lon_mask = (lons >= lon_min) & (lons <= lon_max)

        if not lat_mask.any() or not lon_mask.any():
            logger.warning(
                "[Parquet] El bounding box [%.4f, %.4f, %.4f, %.4f] no intersecta "
                "con los datos del HDF5. Usando todos los píxeles disponibles.",
                lat_min, lon_min, lat_max, lon_max,
            )
            lat_mask = np.ones(n_rows, dtype=bool)
            lon_mask = np.ones(n_cols, dtype=bool)

        lats_crop = lats[lat_mask]
        lons_crop = lons[lon_mask]
        ts_data   = f["timeseries"][:]   # shape: (n_dates, n_rows, n_cols)

    # Construir DataFrame (long format)
    records = []
    for t_idx, date in enumerate(dates):
        slice_data = ts_data[t_idx][np.ix_(lat_mask, lon_mask)] * 1000.0  # m → mm
        for r_idx, lat in enumerate(lats_crop):
            for c_idx, lon in enumerate(lons_crop):
                val = slice_data[r_idx, c_idx]
                if np.isfinite(val):
                    records.append({
                        "lat":         round(float(lat), 6),
                        "lon":         round(float(lon), 6),
                        "date":        date,
                        "deformation": round(float(val), 4),
                        "volcano":     volcano,
                        "year":        year,
                    })

    if not records:
        raise ValueError(
            f"No se extrajeron puntos válidos del HDF5 para '{volcano}' año {year}."
        )

    df = pd.DataFrame(records)
    logger.info(
        "[Parquet] Extraídos %d registros válidos de %d fechas × %d×%d píxeles.",
        len(df), len(dates), lat_mask.sum(), lon_mask.sum(),
    )

    return save_timeseries(df, volcano, year, overwrite=overwrite)


# ---------------------------------------------------------------------------
# Persistencia Fase 2: Capas auxiliares (DEM, Coherencia, Ángulo de Incidencia)
# ---------------------------------------------------------------------------

def aux_parquet_path(volcano: str) -> Path:
    """Retorna la ruta canónica del archivo Parquet auxiliar Fase 2."""
    return _ensure_parquet_dir() / f"aux_{volcano}.parquet"


def save_aux_layers(df: pd.DataFrame, volcano: str) -> Path:
    """Guarda las capas auxiliares Fase 2 (DEM, coherencia, incidencia) de forma atómica."""
    required = {"lat", "lon"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"El DataFrame auxiliar no tiene las columnas requeridas: {missing}")

    out = df.copy()
    out["lat"] = out["lat"].astype(np.float64)
    out["lon"] = out["lon"].astype(np.float64)

    for col in ("height_m", "temporal_coherence", "incidence_angle_deg"):
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce").astype(np.float32)
        else:
            out[col] = np.float32(np.nan)

    if "coherence_source" not in out.columns:
        out["coherence_source"] = "unknown"
    out["coherence_source"] = out["coherence_source"].astype(str)

    out = out[
        ["lat", "lon", "height_m", "temporal_coherence", "incidence_angle_deg", "coherence_source"]
    ].reset_index(drop=True)

    path = aux_parquet_path(volcano)
    tmp_path = path.with_suffix(".parquet.tmp")
    with _get_aux_lock(volcano):
        out.to_parquet(tmp_path, engine="pyarrow", index=False, compression="snappy")
        os.replace(tmp_path, path)

    size_kb = path.stat().st_size / 1024.0
    logger.info(
        "[Parquet Aux] Capas Fase 2 guardadas para '%s': %s (%d píxeles, %.1f KB)",
        volcano, path.name, len(out), size_kb,
    )
    return path


def load_aux_layers(volcano: str) -> Optional[pd.DataFrame]:
    """Carga el archivo Parquet auxiliar Fase 2 si existe."""
    path = aux_parquet_path(volcano)
    if not path.exists():
        return None
    try:
        return pd.read_parquet(path, engine="pyarrow")
    except Exception as exc:
        logger.warning("[Parquet Aux] No se pudo leer %s: %s", path.name, exc)
        return None


def _extract_grid_coords_from_mintpy_h5(geom_f, n_rows: int, n_cols: int) -> tuple[np.ndarray, np.ndarray]:
    """Reconstruye mallas 2D (lat_grid, lon_grid) en WGS84 desde geometryGeo.h5."""
    if "latitude" in geom_f and "longitude" in geom_f:
        lat_grid = geom_f["latitude"][:].astype(np.float64)
        lon_grid = geom_f["longitude"][:].astype(np.float64)
        return lat_grid, lon_grid

    attrs = dict(geom_f.attrs)
    if "height" in geom_f:
        for k, v in geom_f["height"].attrs.items():
            attrs.setdefault(k, v)

    lat0 = float(attrs.get("Y_FIRST", 0.0))
    lon0 = float(attrs.get("X_FIRST", 0.0))
    dlat = float(attrs.get("Y_STEP", -0.001))
    dlon = float(attrs.get("X_STEP", 0.001))

    lat_arr = lat0 + np.arange(n_rows, dtype=np.float64) * dlat
    lon_arr = lon0 + np.arange(n_cols, dtype=np.float64) * dlon
    lon_grid, lat_grid = np.meshgrid(lon_arr, lat_arr)

    if abs(lat0) > 90.0 or abs(lon0) > 180.0:
        import pyproj
        epsg = int(attrs.get("EPSG", 32616))
        transformer = pyproj.Transformer.from_crs(epsg, 4326, always_xy=True)
        lon_grid, lat_grid = transformer.transform(lon_grid, lat_grid)

    return lat_grid, lon_grid


def save_aux_layers_from_mintpy(
    work_dir: Path,
    volcano: str,
    lat_min: float,
    lat_max: float,
    lon_min: float,
    lon_max: float,
) -> Optional[Path]:
    """
    Extrae elevación DEM, ángulo de incidencia y coherencia temporal/espacial
    desde el directorio temporal de MintPy y los persiste en aux_{volcano}.parquet.
    """
    try:
        import h5py
    except ImportError:
        logger.warning("[Parquet Aux] h5py no disponible; omitiendo extracción auxiliar MintPy.")
        return None

    work_dir = Path(work_dir)
    geom_path = work_dir / "inputs" / "geometryGeo.h5"
    if not geom_path.exists():
        logger.warning("[Parquet Aux] No se encontró %s para '%s'.", geom_path, volcano)
        return None

    height_2d: Optional[np.ndarray] = None
    inc_2d: Optional[np.ndarray] = None
    lat_grid: Optional[np.ndarray] = None
    lon_grid: Optional[np.ndarray] = None

    with h5py.File(geom_path, "r") as gf:
        if "height" in gf:
            height_2d = gf["height"][:].astype(np.float32)
        if "incidenceAngle" in gf:
            inc_2d = gf["incidenceAngle"][:].astype(np.float32)
        ref_arr = height_2d if height_2d is not None else inc_2d
        if ref_arr is None:
            logger.warning("[Parquet Aux] geometryGeo.h5 sin 'height' ni 'incidenceAngle'.")
            return None
        n_rows, n_cols = ref_arr.shape[-2], ref_arr.shape[-1]
        if height_2d is not None and height_2d.ndim == 3:
            height_2d = height_2d[0]
        if inc_2d is not None and inc_2d.ndim == 3:
            inc_2d = inc_2d[0]
        lat_grid, lon_grid = _extract_grid_coords_from_mintpy_h5(gf, n_rows, n_cols)

    if height_2d is None:
        height_2d = np.full((n_rows, n_cols), np.nan, dtype=np.float32)
    else:
        height_2d = np.where((height_2d >= -500.0) & (height_2d <= 9000.0), height_2d, np.nan)

    if inc_2d is None:
        inc_2d = np.full((n_rows, n_cols), np.nan, dtype=np.float32)
    else:
        inc_2d = np.where((inc_2d >= 15.0) & (inc_2d <= 65.0), inc_2d, np.nan)

    coh_2d = np.full((n_rows, n_cols), np.nan, dtype=np.float32)
    coherence_source = "unavailable"

    temp_coh_path = work_dir / "temporalCoherence.h5"
    avg_coh_path = work_dir / "avgSpatialCoh.h5"

    if temp_coh_path.exists():
        with h5py.File(temp_coh_path, "r") as cf:
            key = "temporalCoherence" if "temporalCoherence" in cf else next(iter(cf.keys()), None)
            if key and cf[key].shape[-2:] == (n_rows, n_cols):
                arr = cf[key][:].astype(np.float32)
                if arr.ndim == 3:
                    arr = arr[0]
                coh_2d = np.where((arr >= 0.0) & (arr <= 1.0), arr, np.nan)
                coherence_source = "mintpy_temporal_coh"
    elif avg_coh_path.exists():
        with h5py.File(avg_coh_path, "r") as cf:
            key = "coherence" if "coherence" in cf else next(iter(cf.keys()), None)
            if key and cf[key].shape[-2:] == (n_rows, n_cols):
                arr = cf[key][:].astype(np.float32)
                if arr.ndim == 3:
                    arr = arr[0]
                coh_2d = np.where((arr >= 0.0) & (arr <= 1.0), arr, np.nan)
                coherence_source = "mintpy_avg_spatial_coh"

    lat_lo, lat_hi = min(lat_min, lat_max), max(lat_min, lat_max)
    lon_lo, lon_hi = min(lon_min, lon_max), max(lon_min, lon_max)

    bbox_mask = (
        np.isfinite(lat_grid)
        & np.isfinite(lon_grid)
        & (lat_grid >= lat_lo)
        & (lat_grid <= lat_hi)
        & (lon_grid >= lon_lo)
        & (lon_grid <= lon_hi)
    )
    has_any = bbox_mask & (np.isfinite(height_2d) | np.isfinite(coh_2d) | np.isfinite(inc_2d))
    if not np.any(has_any):
        logger.warning("[Parquet Aux] Sin píxeles auxiliares válidos en bbox para '%s'.", volcano)
        return None

    df_aux = pd.DataFrame({
        "lat":                 np.round(lat_grid[has_any], 6),
        "lon":                 np.round(lon_grid[has_any], 6),
        "height_m":            np.round(height_2d[has_any], 2),
        "temporal_coherence":  np.round(coh_2d[has_any], 4),
        "incidence_angle_deg": np.round(inc_2d[has_any], 3),
        "coherence_source":    coherence_source,
    })
    return save_aux_layers(df_aux, volcano)


def _sample_vsizip_geotiff(
    zip_path: Path,
    member_name: str,
    lats_1d: np.ndarray,
    lons_1d: np.ndarray,
) -> Optional[np.ndarray]:
    """Lee únicamente la ventana bbox de un GeoTIFF dentro de un ZIP y lo muestrea en (lats_1d, lons_1d)."""
    import pyproj
    import rasterio
    from rasterio.transform import rowcol
    from rasterio.windows import Window, from_bounds

    vsi_path = f"/vsizip/{zip_path}/{member_name}"
    lon_2d, lat_2d = np.meshgrid(lons_1d, lats_1d)

    with rasterio.open(vsi_path) as src:
        if src.crs is None:
            return None
        if src.crs.to_epsg() == 4326:
            x_2d, y_2d = lon_2d, lat_2d
        else:
            transformer = pyproj.Transformer.from_crs(4326, src.crs, always_xy=True)
            x_2d, y_2d = transformer.transform(lon_2d, lat_2d)

        base_win = from_bounds(
            float(np.min(x_2d)),
            float(np.min(y_2d)),
            float(np.max(x_2d)),
            float(np.max(y_2d)),
            transform=src.transform,
        ).round_offsets().round_lengths()

        pad = 2
        win = Window(
            col_off=int(base_win.col_off) - pad,
            row_off=int(base_win.row_off) - pad,
            width=max(1, int(base_win.width) + 2 * pad),
            height=max(1, int(base_win.height) + 2 * pad),
        )
        win_transform = src.window_transform(win)
        arr = src.read(1, window=win, boundless=True, fill_value=np.nan).astype(np.float32)
        if src.nodata is not None and np.isfinite(src.nodata):
            arr[arr == np.float32(src.nodata)] = np.nan

        rows_idx, cols_idx = rowcol(win_transform, x_2d.ravel(), y_2d.ravel())
        rows_idx = np.asarray(rows_idx, dtype=np.int64).reshape(lat_2d.shape)
        cols_idx = np.asarray(cols_idx, dtype=np.int64).reshape(lat_2d.shape)

        in_bounds = (
            (rows_idx >= 0)
            & (rows_idx < arr.shape[0])
            & (cols_idx >= 0)
            & (cols_idx < arr.shape[1])
        )
        out = np.full(lat_2d.shape, np.nan, dtype=np.float32)
        out[in_bounds] = arr[rows_idx[in_bounds], cols_idx[in_bounds]]
        return out


def save_aux_layers_from_shared_zips(
    volcano: str,
    lats_1d: np.ndarray,
    lons_1d: np.ndarray,
    max_zips: int = 8,
) -> Optional[Path]:
    """
    Construye de forma perezosa y segura para hilos aux_{volcano}.parquet a partir de los
    ZIPs existentes en shared/ sin necesidad de esperar al próximo ciclo MintPy.
    """
    if volcano not in VOLCANOES or len(lats_1d) == 0 or len(lons_1d) == 0:
        return None

    with _get_aux_lock(volcano):
        existing = aux_parquet_path(volcano)
        if existing.exists():
            return existing

        try:
            import zipfile
            import rasterio  # noqa: F401
            import pyproj  # noqa: F401
            from utils.shared_storage import get_track_frame_dir
        except ImportError as exc:
            logger.info("[Parquet Aux] Dependencias no disponibles para ZIP fallback: %s", exc)
            return None

        meta = VOLCANOES[volcano]
        tf_dir = get_track_frame_dir(int(meta["track"]), int(meta["frame"]))
        if not tf_dir.exists():
            return None

        year_dirs = []
        for sub in tf_dir.iterdir():
            if sub.is_dir() and sub.name.isdigit():
                zips = sorted(sub.glob("*.zip"))
                if zips:
                    year_dirs.append((int(sub.name), zips))
        if not year_dirs:
            return None

        year_dirs.sort(key=lambda item: item[0], reverse=True)
        _, all_zips = year_dirs[0]

        ref_zip = all_zips[0]
        height_2d: Optional[np.ndarray] = None
        inc_2d: Optional[np.ndarray] = None

        try:
            with zipfile.ZipFile(ref_zip, "r") as zf:
                names = zf.namelist()
            dem_members = [n for n in names if n.endswith("_dem.tif")]
            theta_members = [n for n in names if n.endswith("_lv_theta.tif")]

            if dem_members:
                dem_raw = _sample_vsizip_geotiff(ref_zip, dem_members[0], lats_1d, lons_1d)
                if dem_raw is not None:
                    height_2d = np.where((dem_raw >= -500.0) & (dem_raw <= 9000.0), dem_raw, np.nan)

            if theta_members:
                theta_raw = _sample_vsizip_geotiff(ref_zip, theta_members[0], lats_1d, lons_1d)
                if theta_raw is not None:
                    inc_raw = np.where(theta_raw > 0.0, 90.0 - np.rad2deg(theta_raw), np.nan)
                    inc_2d = np.where((inc_raw >= 15.0) & (inc_raw <= 65.0), inc_raw, np.nan)
        except Exception as exc:
            logger.warning("[Parquet Aux] Error extrayendo DEM/incidencia de %s: %s", ref_zip.name, exc)

        sample_indices = np.linspace(0, len(all_zips) - 1, min(max_zips, len(all_zips)), dtype=int)
        corr_stack = []
        for idx in np.unique(sample_indices):
            zp = all_zips[int(idx)]
            try:
                with zipfile.ZipFile(zp, "r") as zf:
                    corr_members = [n for n in zf.namelist() if n.endswith("_corr.tif")]
                if not corr_members:
                    continue
                corr_raw = _sample_vsizip_geotiff(zp, corr_members[0], lats_1d, lons_1d)
                if corr_raw is not None:
                    corr_clean = np.where((corr_raw > 0.0) & (corr_raw <= 1.0), corr_raw, np.nan)
                    corr_stack.append(corr_clean)
            except Exception as exc:
                logger.debug("[Parquet Aux] Error leyendo coherencia de %s: %s", zp.name, exc)

        coh_2d = (
            np.nanmean(np.stack(corr_stack, axis=0), axis=0).astype(np.float32)
            if corr_stack
            else np.full((len(lats_1d), len(lons_1d)), np.nan, dtype=np.float32)
        )
        coherence_source = "mean_spatial_coh" if corr_stack else "unavailable"

        if height_2d is None:
            height_2d = np.full((len(lats_1d), len(lons_1d)), np.nan, dtype=np.float32)
        if inc_2d is None:
            inc_2d = np.full((len(lats_1d), len(lons_1d)), np.nan, dtype=np.float32)

        has_any = np.isfinite(height_2d) | np.isfinite(coh_2d) | np.isfinite(inc_2d)
        if not np.any(has_any):
            return None

        lon_2d, lat_2d = np.meshgrid(lons_1d, lats_1d)
        df_aux = pd.DataFrame({
            "lat":                 np.round(lat_2d[has_any], 6),
            "lon":                 np.round(lon_2d[has_any], 6),
            "height_m":            np.round(height_2d[has_any], 2),
            "temporal_coherence":  np.round(coh_2d[has_any], 4),
            "incidence_angle_deg": np.round(inc_2d[has_any], 3),
            "coherence_source":    coherence_source,
        })

        # Escritura directa bajo el mismo lock para evitar deadlock con _get_aux_lock
        out = df_aux[
            ["lat", "lon", "height_m", "temporal_coherence", "incidence_angle_deg", "coherence_source"]
        ].copy()
        out["lat"] = out["lat"].astype(np.float64)
        out["lon"] = out["lon"].astype(np.float64)
        for col in ("height_m", "temporal_coherence", "incidence_angle_deg"):
            out[col] = out[col].astype(np.float32)
        out["coherence_source"] = out["coherence_source"].astype(str)

        tmp_path = existing.with_suffix(".parquet.tmp")
        out.to_parquet(tmp_path, engine="pyarrow", index=False, compression="snappy")
        os.replace(tmp_path, existing)
        logger.info(
            "[Parquet Aux] Capas Fase 2 generadas desde shared ZIPs para '%s' (%d píxeles, fuente=%s)",
            volcano, len(out), coherence_source,
        )
        return existing
