import logging
from datetime import datetime, timedelta, timezone
from celery import shared_task, chain
from celery.result import AsyncResult

from utils.timeseries_parquet import VOLCANOES, list_available_years, get_parquet_latest_date
from utils.shared_storage import (
    get_track_frame_groups,
    get_shared_dir,
    get_existing_pair_keys,
    get_latest_zip_date,
    pair_key_from_granules,
    all_volcanoes_processed,
    is_year_complete,
    previous_year_zips_cleared,
)
from tasks.automated_pipeline import (
    pipeline_submit_hyp3,
    pipeline_wait_and_download,
    pipeline_run_mintpy,
    pipeline_finalize_and_cleanup,
    launch_process_only,
    _get_redis,
    _pipeline_lock_key,
    is_download_lock_active,
    is_volcano_mintpy_locked,
)

logger = logging.getLogger(__name__)


def _download_task_id(track: int, frame: int, year: int) -> str:
    """ID único para la tarea de descarga de un grupo track/frame/año.
    Celery descarta tareas con ID duplicado si ya están en cola o corriendo.
    """
    return f"pipeline-download-track{track}-frame{frame}-{year}"


def _is_download_running(track: int, frame: int, year: int) -> bool:
    """Retorna True si ya hay una descarga activa para este grupo/año.
    Si detecta un lock huérfano (la tarea Celery no existe o terminó/fue revocada),
    lo limpia automáticamente para evitar estancamientos perpetuos.
    """
    task_id = _download_task_id(track, frame, year)
    try:
        from celery_app import celery_app
        result = AsyncResult(task_id, app=celery_app)
        state = result.state
    except Exception as exc:
        logger.warning("No se pudo consultar estado de AsyncResult(%s): %s", task_id, exc)
        state = "UNKNOWN"

    # Si Celery confirma un estado activo real
    if state in ("STARTED", "RECEIVED", "RETRY"):
        return True

    # Si la tarea fue revocada o falló, asegurar que cualquier lock en Redis se limpie
    if state in ("REVOKED", "FAILURE"):
        if is_download_lock_active(track, frame, year):
            logger.warning(
                "Orquestador: Tarea %s está en estado %s pero el lock sigue activo. "
                "Limpiando lock huérfano para track%d_frame%d/%d.",
                task_id, state, track, frame, year,
            )
            from tasks.automated_pipeline import _release_lock
            _release_lock(track, frame, year)
        return False

    # Si hay lock activo en Redis
    if is_download_lock_active(track, frame, year):
        # En Celery, si una tarea nunca existió o su resultado expiró, result.state es "PENDING".
        # Si tiene lock pero no está en STARTED/RECEIVED/RETRY, verificamos si está viva en el worker.
        try:
            from celery_app import celery_app
            inspector = celery_app.control.inspect(timeout=1.0)
            active_tasks = inspector.active() or {}
            reserved_tasks = inspector.reserved() or {}
            all_running_ids = {
                t["id"]
                for worker_tasks in list(active_tasks.values()) + list(reserved_tasks.values())
                for t in worker_tasks
            }
            if task_id in all_running_ids:
                return True
        except Exception as e:
            logger.debug("No se pudo inspeccionar workers activos de Celery: %s", e)

        # Si no encontramos la tarea activa en workers, verificamos el contenido del lock
        r = _get_redis()
        lock_val = r.get(_pipeline_lock_key(track, frame, year))
        if lock_val == task_id and result.state not in ("STARTED", "RECEIVED", "RETRY"):
            # Lock huérfano (la tarea no está corriendo activamente)
            logger.warning(
                "Orquestador: Lock huérfano detectado para %s (task_id=%s, state=%s). "
                "Liberando automáticamente.",
                _pipeline_lock_key(track, frame, year), task_id, result.state,
            )
            from tasks.automated_pipeline import _release_lock
            _release_lock(track, frame, year)
            return False

        return True

    return False


def _launch_download_for_group(track: int, frame: int, year: int,
                               start_iso: str, end_iso: str) -> None:
    """Encola la cadena de descarga (submit → wait → download) para un grupo track/frame/año.
    Tras la descarga, lanza el procesamiento MintPy para cada volcán del grupo.
    """
    if _is_download_running(track, frame, year):
        logger.info(
            "Orquestador: Descarga para track%d_frame%d/%d ya activa. Omitiendo.",
            track, frame, year,
        )
        return

    groups = get_track_frame_groups()
    volcanoes = groups.get((track, frame), [])
    group_label = f"track{track}_frame{frame}-{year}"
    logger.info("Orquestador: Lanzando descarga para %s [%s → %s]",
                group_label, start_iso, end_iso)

    # Cadena: submit → wait_download → (procesar cada volcán en secuencia)
    # Los pasos de MintPy se encolan individualmente después de la descarga
    # para no bloquear si uno falla.
    workflow = chain(
        pipeline_submit_hyp3.s(track, frame, year, start_iso, end_iso),
        pipeline_wait_and_download.s(),
        _enqueue_volcano_processing.s(volcanoes=volcanoes),
    )
    task_id = _download_task_id(track, frame, year)
    workflow.apply_async(queue="geodesk_heavy", task_id=task_id)


@shared_task(bind=True, queue="geodesk_heavy")
def _enqueue_volcano_processing(self, prev_result: dict, volcanoes: list):
    """Tarea intermedia: al finalizar la descarga, encola el procesamiento
    MintPy para cada volcán del grupo de forma independiente.
    """
    track = prev_result.get("track")
    frame = prev_result.get("frame")
    year  = prev_result.get("year")

    if prev_result.get("skipped"):
        logger.info(
            "Orquestador: Ejecución duplicada omitida para track%d_frame%d/%d.",
            track, frame, year,
        )
        return prev_result

    got_new_zips = bool(
        prev_result.get("downloaded_new", 0) > 0
        or prev_result.get("local_completed", 0) > 0
    )
    if not got_new_zips and all_volcanoes_processed(track, frame, year):
        logger.info(
            "Orquestador: Sin nuevos ZIPs descargados y todos los volcanes de "
            "track%d_frame%d/%d ya tienen Parquet. Omitiendo reproceso MintPy.",
            track, frame, year,
        )
        return prev_result

    if not got_new_zips:
        # No hubo descarga nueva pero faltan Parquets — lanzar procesamiento si hay ZIPs disponibles
        logger.info(
            "Orquestador: Sin nuevos ZIPs descargados para track%d_frame%d/%d. "
            "Verificando si hay ZIPs en shared/ para procesar.",
            track, frame, year,
        )

    shared_dir = get_shared_dir(track, frame, year)
    has_zips = shared_dir.exists() and bool(list(shared_dir.glob("*.zip")))

    if not has_zips:
        logger.warning(
            "Orquestador: No hay ZIPs en shared/ para track%d_frame%d/%d. "
            "No se lanzará procesamiento.",
            track, frame, year,
        )
        return prev_result

    logger.info(
        "Orquestador: Lanzando procesamiento MintPy para %d volcanes "
        "(track%d_frame%d/%d): %s",
        len(volcanoes), track, frame, year, volcanoes,
    )

    lock_task_id = prev_result.get("lock_task_id")

    for volcano in volcanoes:
        base = {**prev_result, "volcano": volcano, "lock_task_id": lock_task_id}
        volcano_workflow = chain(
            pipeline_run_mintpy.s(base, volcano),
            pipeline_finalize_and_cleanup.s(),
        )
        volcano_workflow.apply_async(queue="geodesk_heavy")

    return prev_result


# ---------------------------------------------------------------------------
# CRON: Actualización mensual (día 1 de cada mes)
# ---------------------------------------------------------------------------

@shared_task(name="tasks.orchestrator.monthly_cron_update")
def monthly_cron_update():
    """Se ejecuta el primer día de cada mes.
    Verifica el año en curso (o el recién cerrado si es enero) hasta el mes
    que acaba de terminar; `pipeline_submit_hyp3` filtra los ZIPs ya descargados
    en shared/ para no perder pares puente entre meses consecutivos ni meses atrasados.
    """
    now = datetime.now(timezone.utc)

    # Calcular el fin del mes anterior
    first_of_this_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last_month_end = first_of_this_month - timedelta(seconds=1)
    year = last_month_end.year

    start_iso = f"{year}-01-01T00:00:00Z"
    end_iso   = last_month_end.strftime("%Y-%m-%dT%H:%M:%SZ")

    logger.info(
        "Orquestador [cron mensual]: Descargando imágenes de %s → %s (año %d)",
        start_iso, end_iso, year,
    )

    groups = get_track_frame_groups()
    for (track, frame) in groups:
        _launch_download_for_group(track, frame, year, start_iso, end_iso)


def _find_missing_pairs_for_year(track: int, frame: int, year: int) -> list[tuple[str, str]]:
    """Consulta ASF para detectar si existen pares nuevos en el año indicado
    que aún no están descargados en shared/.
    """
    try:
        from routes.solicitar_imagenes_automatico import search_scenes, build_pairs

        start_iso = f"{year}-01-01T00:00:00Z"
        end_iso   = f"{year}-12-31T23:59:59Z"
        results = search_scenes(
            start_iso, end_iso,
            ruta=track, marco=frame,
            direction="DESCENDING",
        )
        all_pairs = build_pairs(results, day_interval=12)
        if not all_pairs:
            return []
        existing_keys = get_existing_pair_keys(track, frame, year)
        return [
            (g1, g2) for g1, g2 in all_pairs
            if pair_key_from_granules(g1, g2) not in existing_keys
        ]
    except Exception as exc:
        logger.warning(
            "Orquestador: No se pudieron verificar pares faltantes para track%d_frame%d/%d: %s",
            track, frame, year, exc,
        )
        return []


# ---------------------------------------------------------------------------
# CRON: Bootstrap de datos históricos (diario, 06:00 AM)
# ---------------------------------------------------------------------------

@shared_task(name="tasks.orchestrator.bootstrap_historical")
def bootstrap_historical():
    """Verifica qué años históricos faltan y lanza el pipeline para calcularlos.

    Procesa los años en orden estricto (2024 → 2025 → ...):
    - No inicia el año N+1 si el año N aún no terminó (Parquet no guardado
      o ZIPs del año N todavía presentes en shared/).
    - Si los ZIPs ya están en shared/ (p.ej. después de la migración), lanza
      directamente el procesamiento MintPy sin re-descargar.
    - Para el año en curso, aunque ya exista un Parquet parcial, verifica si
      hay pares nuevos en ASF que aún no estén en shared/ para ponerlo al día.
    """
    logger.info("Orquestador [bootstrap]: Verificando datos históricos faltantes...")

    current_year = datetime.now(timezone.utc).year
    # Procesar desde 2024 hasta el año en curso
    historical_years = list(range(2024, current_year + 1))

    groups = get_track_frame_groups()

    for (track, frame), volcanoes in groups.items():
        group_label = f"track{track}_frame{frame}"

        for year in historical_years:
            # --- Verificar si todos los volcanes del grupo ya tienen Parquet ---
            if all_volcanoes_processed(track, frame, year):
                if year == current_year:
                    if not previous_year_zips_cleared(track, frame, year):
                        logger.info(
                            "[%s] El año anterior (%d) aún tiene ZIPs en shared/. "
                            "Esperando antes de actualizar %d.",
                            group_label, year - 1, year,
                        )
                        break
                    if _is_download_running(track, frame, year):
                        logger.info(
                            "[%s] Pipeline para %d ya activo. Omitiendo.",
                            group_label, year,
                        )
                        break
                    missing_pairs = _find_missing_pairs_for_year(track, frame, year)
                    if missing_pairs:
                        logger.info(
                            "[%s/%d] Año en curso con %d pares nuevos en ASF "
                            "(Parquet parcial existente). Lanzando actualización incremental.",
                            group_label, year, len(missing_pairs),
                        )
                        _launch_download_for_group(
                            track, frame, year,
                            f"{year}-01-01T00:00:00Z", f"{year}-12-31T23:59:59Z",
                        )
                        break

                    latest_zip_dt = get_latest_zip_date(track, frame, year)
                    if latest_zip_dt is not None:
                        latest_zip_day = latest_zip_dt.date()
                        outdated = []
                        for volcano in volcanoes:
                            if is_volcano_mintpy_locked(volcano, year):
                                logger.info(
                                    "[%s/%d] %s ya tiene MintPy en ejecución. Omitiendo.",
                                    group_label, year, volcano,
                                )
                                continue
                            pq_dt = get_parquet_latest_date(volcano, year)
                            if pq_dt is None or pq_dt.date() < latest_zip_day:
                                outdated.append(volcano)
                        if outdated:
                            logger.info(
                                "[%s/%d] ZIPs en shared/ llegan hasta %s; "
                                "reprocesando %d volcanes desactualizados: %s",
                                group_label,
                                year,
                                latest_zip_day.isoformat(),
                                len(outdated),
                                outdated,
                            )
                            for volcano in outdated:
                                launch_process_only(volcano, year)
                            break
                logger.info(
                    "[%s] Año %d ya procesado para todos los volcanes. Continuando.",
                    group_label, year,
                )
                continue

            # --- Verificar secuencia: no empezar año N si N-1 no está limpio ---
            if not previous_year_zips_cleared(track, frame, year):
                logger.info(
                    "[%s] El año anterior (%d) aún tiene ZIPs en shared/. "
                    "Esperando antes de procesar %d.",
                    group_label, year - 1, year,
                )
                # No procesar años posteriores de este grupo en esta vuelta
                break

            # --- Verificar si ya hay descarga/proceso en curso ---
            if _is_download_running(track, frame, year):
                logger.info(
                    "[%s] Pipeline para %d ya activo. Omitiendo.",
                    group_label, year,
                )
                # Tampoco continuar con años posteriores mientras este siga
                break

            # --- Verificar si los ZIPs ya están en shared/ (caso post-migración) ---
            shared_dir = get_shared_dir(track, frame, year)
            has_existing_zips = (
                shared_dir.exists() and bool(list(shared_dir.glob("*.zip")))
            )

            if has_existing_zips:
                # Los ZIPs ya están — solo lanzar el procesamiento MintPy
                logger.info(
                    "[%s/%d] ZIPs encontrados en shared/ (%d archivos). "
                    "Lanzando solo procesamiento MintPy (sin re-descargar).",
                    group_label, year,
                    len(list(shared_dir.glob("*.zip"))),
                )
                for volcano in volcanoes:
                    from utils.timeseries_parquet import list_available_years
                    if year in list_available_years(volcano):
                        logger.info(
                            "[%s/%d] %s ya tiene Parquet. Omitiendo.",
                            group_label, year, volcano,
                        )
                        continue
                    launch_process_only(volcano, year)
            else:
                # No hay ZIPs — descargar el año completo
                start_iso = f"{year}-01-01T00:00:00Z"
                end_iso   = f"{year}-12-31T23:59:59Z"
                logger.info(
                    "[%s/%d] No hay ZIPs en shared/. Lanzando descarga completa del año.",
                    group_label, year,
                )
                _launch_download_for_group(track, frame, year, start_iso, end_iso)

            # Solo procesar un año a la vez por grupo para evitar saturar el disco
            break
