import json
import logging
import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
import numpy as np
import pandas as pd

from utils.insar_analytics import (
    build_comparison,
    build_export_csv,
    build_export_geojson,
    build_grid,
    build_overview,
    build_timeseries,
    build_transect,
)
from utils.timeseries_parquet import (
    VOLCANOES,
    concatenate_timeseries,
    list_all_available,
    list_available_years,
    load_timeseries,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/viz", tags=["Visualization"])

BASE_DIR     = Path(__file__).resolve().parent.parent
RESULTS_DIR  = BASE_DIR / "mintpy_results"
PREVIEWS_DIR = RESULTS_DIR / "phase_previews"


PIPELINE_STEPS = [
    {
        "id":          "raw_phase",
        "order":       1,
        "label":       "Fase InSAR Original",
        "description": "Fase interferométrica cruda en radianes. Contiene la señal de deformación mezclada con ruido atmosférico, rampas orbitales y artefactos topográficos.",
        "unit":        "radianes",
        "file_key":    "raw_url",
        "color_scheme":"RdYlGn_r",
        "available_from": "HyP3",
    },
    {
        "id":          "corrected_phase",
        "order":       2,
        "label":       "Fase Corregida (MintPy)",
        "description": "Fase tras aplicar correcciones de rampa orbital y referencia espacial. La señal de deformación es más visible pero aún contiene señal troposférica.",
        "unit":        "radianes",
        "file_key":    "corrected_url",
        "color_scheme":"RdYlGn_r",
        "available_from": "MintPy",
    },
    {
        "id":          "pre_pyaps",
        "order":       3,
        "label":       "Velocidad Pre-ERA5",
        "description": "Mapa de velocidad de deformación antes de aplicar la corrección troposférica con PyAPS + ERA5. Puede mostrar patrones artificiales vinculados a la topografía y estaciones húmedas.",
        "unit":        "mm/año",
        "file_key":    "quiver_up",
        "color_scheme":"RdBu_r",
        "available_from": "MintPy (pre-ERA5)",
    },
    {
        "id":          "post_pyaps",
        "order":       4,
        "label":       "Velocidad Post-ERA5",
        "description": "Mapa final de velocidad de deformación tras corrección troposférica con ERA5 de ECMWF. Esta es la señal tectónica/volcánica más limpia disponible.",
        "unit":        "mm/año",
        "file_key":    "quiver_up",
        "color_scheme":"RdBu_r",
        "available_from": "MintPy + PyAPS/ERA5",
    },
    {
        "id":          "timeseries",
        "order":       5,
        "label":       "Serie Temporal de Deformación",
        "description": "Evolución acumulada de la deformación en milímetros a lo largo del tiempo. Múltiples años se encadenan con offset matemático para continuidad. Permite identificar tendencias, aceleraciones y anomalías estacionales.",
        "unit":        "mm (acumulado)",
        "file_key":    None,
        "color_scheme": None,
        "available_from": "Parquet histórico + MintPy actual",
    },
    {
        "id":          "multi_year",
        "order":       6,
        "label":       "Comparativa Multi-Anual",
        "description": "Vista comparativa de los resultados finales de cada año disponible. Permite observar la evolución interanual de la actividad volcánica y tasas de deformación.",
        "unit":        "mm/año",
        "file_key":    None,
        "color_scheme": "RdBu_r",
        "available_from": "Parquet histórico",
    },
]


@router.get("/pipeline/steps")
def get_pipeline_steps():
    """
    Retorna la lista de pasos del pipeline con su orden, descripción y
    disponibilidad. El frontend usa esto para construir el stepper visual.
    """
    # Verificar cuáles pasos tienen archivos disponibles
    steps_with_status = []
    for step in PIPELINE_STEPS:
        step_data = dict(step)

        # Verificar si hay previsualizaciones disponibles
        if step["id"] in ("raw_phase", "corrected_phase"):
            previews = list(PREVIEWS_DIR.glob("*.png")) if PREVIEWS_DIR.exists() else []
            step_data["has_data"] = len(previews) > 0
        elif step["id"] in ("pre_pyaps", "post_pyaps"):
            quiver_up = RESULTS_DIR / "quiver_up.png"
            step_data["has_data"] = quiver_up.exists()
        elif step["id"] == "timeseries":
            available = list_all_available()
            step_data["has_data"] = bool(available)
            step_data["available_years"] = available
        elif step["id"] == "multi_year":
            available = list_all_available()
            step_data["has_data"] = any(len(v) > 0 for v in available.values())
            step_data["available_years"] = available
        else:
            step_data["has_data"] = False

        steps_with_status.append(step_data)

    return {"ok": True, "steps": steps_with_status}


@router.get("/pipeline/preview/{step_id}")
def get_pipeline_preview(step_id: str):
    """
    Retorna la imagen PNG de previsualización de un paso específico del pipeline.
    Para fases individuales, se retorna la primera previsualización disponible.
    Para mapas de velocidad, se retorna el quiver_up o quiver_ew.
    """
    step = next((s for s in PIPELINE_STEPS if s["id"] == step_id), None)
    if not step:
        raise HTTPException(status_code=404, detail=f"Paso '{step_id}' no encontrado.")

    if step_id in ("raw_phase", "corrected_phase"):
        previews = sorted(PREVIEWS_DIR.glob("*.png")) if PREVIEWS_DIR.exists() else []
        if not previews:
            raise HTTPException(status_code=404, detail="No hay previsualizaciones de fase disponibles.")
        # Seleccionar raw o corrected según el paso
        keyword = "raw" if step_id == "raw_phase" else "corrected"
        matching = [p for p in previews if keyword in p.name.lower()]
        target = matching[0] if matching else previews[0]
        return FileResponse(target, media_type="image/png")

    elif step_id in ("pre_pyaps", "post_pyaps"):
        quiver = RESULTS_DIR / "quiver_up.png"
        if not quiver.exists():
            raise HTTPException(status_code=404, detail="Mapa de velocidad no disponible aún.")
        return FileResponse(quiver, media_type="image/png")

    raise HTTPException(
        status_code=400,
        detail=f"El paso '{step_id}' no tiene previsualización de imagen estática.",
    )


@router.get("/timeseries/available")
def get_available_timeseries():
    """
    Retorna qué volcanes y años tienen datos históricos en Parquet.
    El frontend usa esto para saber qué pestañas/filtros mostrar.
    """
    available = list_all_available()
    return {
        "ok":        True,
        "available": available,
        "total_years": sum(len(y) for y in available.values()),
    }


def _validate_viz_params(
    volcano: Optional[str] = None,
    projection: str = "los",
    min_coherence: float = 0.0,
) -> None:
    if volcano is not None and volcano not in VOLCANOES:
        raise HTTPException(
            status_code=404,
            detail=f"Volcán '{volcano}' no reconocido. Opciones: {list(VOLCANOES.keys())}",
        )
    if projection not in ("los", "vertical"):
        raise HTTPException(
            status_code=400,
            detail="El parámetro 'projection' debe ser 'los' o 'vertical'.",
        )
    if not (0.0 <= min_coherence <= 0.95):
        raise HTTPException(
            status_code=400,
            detail="El parámetro 'min_coherence' debe estar entre 0.0 y 0.95.",
        )


@router.get("/overview")
def get_observatory_overview(
    projection: str = Query("los", description="Proyección: 'los' o 'vertical'"),
    min_coherence: float = Query(0.0, description="Umbral mínimo de coherencia (0.0–0.95)"),
):
    """Resumen nacional de los 5 volcanes monitoreados (Fase 1 + Fase 2)."""
    _validate_viz_params(None, projection, min_coherence)
    try:
        return build_overview(projection=projection, min_coherence=min_coherence)
    except Exception as exc:
        logger.exception("[Viz] Error construyendo overview: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


@router.get("/volcanoes/{volcano}/grid")
def get_volcano_grid(
    volcano: str,
    metric: str = Query("velocity", description="'velocity' (mm/año) o 'cumulative' (mm)"),
    period: str = Query("all", description="'all' o año específico (ej. '2026')"),
    projection: str = Query("los", description="'los' o 'vertical'"),
    min_coherence: float = Query(0.0, description="Umbral de coherencia Fase 2 (0.0–0.95)"),
):
    """Retorna la malla espacial completa del volcán con DEM y coherencia para render en canvas."""
    _validate_viz_params(volcano, projection, min_coherence)
    try:
        return build_grid(
            volcano=volcano,
            metric=metric,
            period=period,
            projection=projection,
            min_coherence=min_coherence,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/volcanoes/{volcano}/timeseries")
def get_volcano_timeseries_decomposed(
    volcano: str,
    mode: str = Query("crater", description="crater | p95 | p05 | mean | pixel"),
    lat: Optional[float] = Query(None),
    lon: Optional[float] = Query(None),
    radius_m: Optional[float] = Query(None, description="Radio espacial en metros"),
    ref_lat: Optional[float] = Query(None, description="Latitud Punto B para modo diferencial A-B"),
    ref_lon: Optional[float] = Query(None, description="Longitud Punto B para modo diferencial A-B"),
    ref_radius_m: Optional[float] = Query(None),
    period: str = Query("all"),
    projection: str = Query("los"),
    min_coherence: float = Query(0.0),
):
    """Serie temporal descompuesta (observado, P25–P75, tendencia, estacional, residuos ±2σ)."""
    _validate_viz_params(volcano, projection, min_coherence)
    try:
        return build_timeseries(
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
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/volcanoes/{volcano}/transect")
def get_volcano_transect(
    volcano: str,
    orientation: str = Query("we", description="'we', 'ns' o 'custom'"),
    start_lat: Optional[float] = Query(None),
    start_lon: Optional[float] = Query(None),
    end_lat: Optional[float] = Query(None),
    end_lon: Optional[float] = Query(None),
    period: str = Query("all"),
    projection: str = Query("los"),
    min_coherence: float = Query(0.0),
):
    """Perfil espacial de velocidad, acumulado y elevación DEM a lo largo de una transecta."""
    _validate_viz_params(volcano, projection, min_coherence)
    try:
        return build_transect(
            volcano=volcano,
            orientation=orientation,
            start_lat=start_lat,
            start_lon=start_lon,
            end_lat=end_lat,
            end_lon=end_lon,
            period=period,
            projection=projection,
            min_coherence=min_coherence,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/compare")
def get_volcano_comparison(
    volcanoes: Optional[str] = Query(None, description="IDs separados por coma"),
    mode: str = Query("crater", description="crater | p95 | p05 | mean"),
    projection: str = Query("los"),
    min_coherence: float = Query(0.0),
):
    """Comparativa multi-volcán sincronizada y métricas tabulares."""
    _validate_viz_params(None, projection, min_coherence)
    selected = [v.strip() for v in volcanoes.split(",") if v.strip()] if volcanoes else None
    try:
        return build_comparison(
            volcanoes=selected,
            mode=mode,
            projection=projection,
            min_coherence=min_coherence,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/volcanoes/{volcano}/export")
def export_volcano_data(
    volcano: str,
    format: str = Query("csv", description="'csv' o 'geojson'"),
    mode: str = Query("crater"),
    lat: Optional[float] = Query(None),
    lon: Optional[float] = Query(None),
    radius_m: Optional[float] = Query(None),
    ref_lat: Optional[float] = Query(None),
    ref_lon: Optional[float] = Query(None),
    ref_radius_m: Optional[float] = Query(None),
    period: str = Query("all"),
    projection: str = Query("los"),
    min_coherence: float = Query(0.0),
):
    """Descarga científica en CSV (serie temporal) o GeoJSON (malla de velocidad y capas Fase 2)."""
    _validate_viz_params(volcano, projection, min_coherence)
    fmt = format.lower().strip()
    if fmt not in ("csv", "geojson"):
        raise HTTPException(status_code=400, detail="Formato inválido. Use 'csv' o 'geojson'.")
    try:
        if fmt == "csv":
            filename, csv_content = build_export_csv(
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
            return Response(
                content=csv_content,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )
        else:
            filename, geojson = build_export_geojson(
                volcano=volcano,
                period=period,
                projection=projection,
                min_coherence=min_coherence,
            )
            return Response(
                content=json.dumps(geojson, ensure_ascii=False),
                media_type="application/geo+json; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/timeseries/{volcano}")
def get_timeseries(
    volcano: str,
    years: Optional[str] = Query(None, description="Años históricos separados por coma, ej: 2024,2025"),
):
    """
    Endpoint legado compatible para serie temporal concatenada desde Parquet (sin CSV sintético).
    """
    if volcano not in VOLCANOES and volcano != "national":
        raise HTTPException(
            status_code=404,
            detail=f"Volcán '{volcano}' no reconocido. Opciones: {list(VOLCANOES.keys())} + 'national'",
        )

    if years:
        try:
            historical_years = [int(y.strip()) for y in years.split(",")]
        except ValueError:
            raise HTTPException(status_code=400, detail="El parámetro 'years' debe ser una lista de enteros separados por coma.")
    else:
        historical_years = list_available_years(volcano)

    if not historical_years:
        raise HTTPException(
            status_code=404,
            detail=f"No hay datos históricos disponibles para '{volcano}'.",
        )

    try:
        df = concatenate_timeseries(volcano, historical_years, None)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    MAX_POINTS = 5000
    if len(df) > MAX_POINTS:
        step = max(1, len(df) // MAX_POINTS)
        df = df.iloc[::step].head(MAX_POINTS)

    df = df.replace([np.inf, -np.inf], np.nan).dropna(subset=["date", "deformation", "lat", "lon"])
    df["date"] = df["date"].dt.strftime("%Y-%m-%d")
    records = df[["date", "deformation", "lat", "lon", "year"]].to_dict(orient="records")

    return {
        "ok": True,
        "volcano": volcano,
        "n_points": len(records),
        "historical_years": historical_years,
        "records": records,
    }


@router.get("/volcanoes")
def get_volcanoes():
    """
    Retorna las coordenadas y metadatos de los 5 volcanes de monitoreo permanente.
    """
    result = []
    for key, meta in VOLCANOES.items():
        years = list_available_years(key)
        result.append({
            "id":                 key,
            "name":               meta["name"],
            "short_name":         meta.get("short_name", meta["name"]),
            "lat":                meta["lat"],
            "lon":                meta["lon"],
            "bbox":               meta["bbox"],
            "summit_elevation_m": meta.get("summit_elevation_m"),
            "region":             meta.get("region"),
            "volcano_type":       meta.get("volcano_type"),
            "years_available":    years,
            "has_data":           len(years) > 0,
        })
    return {"ok": True, "volcanoes": result}


@router.get("/results/latest")
def get_latest_results():
    """
    Retorna el resumen del último procesamiento disponible (latest_results.json).
    Incluye estadísticas, modo de procesamiento y timestamps.
    Disponible para usuarios públicos (no requiere autenticación).
    """
    results_file = RESULTS_DIR / "latest_results.json"
    if not results_file.exists():
        return {
            "ok":      False,
            "message": "No hay resultados de procesamiento disponibles aún.",
            "results": None,
        }
    try:
        import json
        data = json.loads(results_file.read_text(encoding="utf-8"))
        return {"ok": True, "results": data}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error leyendo resultados: {exc}")


@router.get("/results/images")
def list_result_images():
    """
    Lista las imágenes de resultados disponibles (quiver, mapas de velocidad).
    Retorna URLs relativas para que el frontend las muestre directamente.
    """
    images = {}
    for fname, key in [
        ("quiver_up.png",  "velocity_vertical"),
        ("quiver_ew.png",  "velocity_eastwest"),
    ]:
        path = RESULTS_DIR / fname
        if path.exists():
            images[key] = f"/api/mintpy/result_image/{fname}"

    previews = []
    if PREVIEWS_DIR.exists():
        for p in sorted(PREVIEWS_DIR.glob("*.png"))[:10]:  # Máximo 10 previsualizaciones
            previews.append({
                "filename": p.name,
                "url":      f"/api/mintpy/phase_preview/{p.name}",
            })

    return {
        "ok":      True,
        "images":  images,
        "previews": previews,
    }
