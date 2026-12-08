# GeoDesk `insar-worker` (Rust + ISCE2)

Servicio aislado de procesamiento interferométrico local para GeoDesk. Funciona como **fallback automático** cuando se agotan los créditos ("tokens") de ASF HyP3 y **únicamente** procesa pares cuando el servicio principal (`geodesk`) está inactivo (sin ejecuciones activas de MintPy ni tareas en `geodesk_heavy`).

## Características

- **Orquestador en Rust (`insar-worker`)**:
  - Concurrencia estricta = **1 par a la vez**.
  - Descarga concurrente y reanudable (`Range`) de SLCs crudos desde ASF/Earthdata sin filtrar credenciales `Basic Auth` a redirecciones S3/CloudFront.
  - Coordinación en Redis mediante `geodesk:main_busy:*`, `geodesk_heavy` y `geodesk:pause_local_insar`.
  - Gestión de disco (`MIN_FREE_DISK_GB`) y limpieza automática de caché SLC (`MAX_SLC_CACHE_GB`).
- **Motor ISCE2 (`topsApp.py`) + SNAPHU + Copernicus GLO-30**:
  - Detecta y recorta automáticamente únicamente los sub-swaths y la región (`bbox`) del grupo de volcanes para caber dentro del límite de **8 GB de RAM**.
  - Empaqueta los productos resultantes en ZIPs compatibles con HyP3 (`INSAR_GAMMA`) alineados al grid exacto (`EPSG:32616`, 80 m) de los ZIPs ya existentes en `/app/alaska_descargas/shared/`.

## Despliegue en Dokploy (`Mintpy Analysis / production`)

1. **Desplegar primero la actualización del servicio principal (`geodesk`)** para que publique las marcas `geodesk:main_busy:*` y active el puente en `automated_pipeline.py` (las variables existentes y los volúmenes de datos/timeline no cambian).
   - Opcional en `geodesk`: `LOCAL_INSAR_FALLBACK_ENABLED=true` (habilitado por defecto).
2. En Dokploy → proyecto **Mintpy Analysis / production** → **+ Create Service → Compose**:
   - Apuntar al mismo repositorio y configurar el **Compose Path** en `./insar-worker/docker-compose.yml` (o contexto `./insar-worker`).
   - En **Environment Variables** del nuevo servicio copiar las variables de `insar-worker/.env.example`:
     - `ASF_USERNAME` y `ASF_PASSWORD` (o `HYP3_USERNAME` / `HYP3_PASSWORD`, cuenta Earthdata).
     - `REDIS_URL=redis://redis:6379/0`
     - `GEODESK_DOWNLOADS_VOLUME=mintpy-analysis-geodesk-jiq1qs_geodesk_downloads`
     - `GEODESK_NETWORK=mintpy-analysis-geodesk-jiq1qs_default`
3. **Hacer Deploy** en Dokploy.
   - Nota: El primer build descargará e instalará ISCE2 + GDAL + Rust (~varios minutos).

## Verificación rápida tras el deploy

- Revisar el estado combinado desde el backend principal (`admin`):
  - `GET /api/admin/local-insar/status`
  - `POST /api/admin/local-insar/pause` / `POST /api/admin/local-insar/resume`
- Healthcheck interno del contenedor `insar-worker`:
  - `curl http://insar-worker:8090/health`
- Prueba manual controlada de un solo par (sin tocar los Parquets de 2024–2026), pasando un `output_dir` temporal dentro del volumen compartido:
  - `POST http://insar-worker:8090/jobs` con JSON `{ "granule1": "...", "granule2": "...", "track": 128, "frame": 547, "year": 2026, "output_dir": "/app/alaska_descargas/.test_local_insar" }`
