# Stage 1: Build static/release Rust orchestrator binary
FROM rust:1-slim AS rust-builder

WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends pkg-config ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY Cargo.toml ./
RUN mkdir -p src && echo "fn main() {}" > src/main.rs && cargo build --release && rm -rf src

COPY src ./src
RUN touch src/main.rs && cargo build --release

# Stage 2: ISCE2 + SNAPHU + GDAL runtime + Rust binary
FROM mambaorg/micromamba:latest

USER root
ENV DEBIAN_FRONTEND=noninteractive \
    MAMBA_ROOT_PREFIX=/opt/conda

RUN micromamba install -y --name base --channel conda-forge \
    python=3.11 \
    isce2 \
    snaphu \
    gdal \
    rasterio \
    pyproj \
    scipy \
    "numpy<2.0" \
    lxml \
    curl \
    dem_stitcher \
    sentineleof \
    && micromamba clean --all --yes

ENV PATH="/opt/conda/bin:${PATH}" \
    ISCE_HOME=/opt/conda/lib/python3.11/site-packages/isce \
    ISCE_STACK=/opt/conda/share/isce2 \
    ISCE_PYTHON=/opt/conda/bin/python3 \
    PROJ_DATA=/opt/conda/share/proj \
    PROJ_LIB=/opt/conda/share/proj \
    GDAL_DATA=/opt/conda/share/gdal

ENV PATH="${ISCE_HOME}/bin:${ISCE_HOME}/applications:${PATH}" \
    PYTHONPATH="${ISCE_HOME}:${ISCE_HOME}/applications:${ISCE_HOME}/components:${ISCE_HOME}/library:${ISCE_STACK}"

RUN /opt/conda/bin/python3 -c "import numpy, isce, rasterio, dem_stitcher, eof; from contrib.Snaphu.Snaphu import Snaphu; from osgeo import osr; s = osr.SpatialReference(); assert s.ImportFromEPSG(4326) == 0; assert int(numpy.__version__.split('.')[0]) < 2, f'Unexpected numpy {numpy.__version__}'; print('Verified ISCE2 runtime with numpy', numpy.__version__)"

WORKDIR /app
COPY --from=rust-builder /build/target/release/insar-worker /app/insar-worker
COPY scripts /app/scripts
RUN chmod +x /app/insar-worker /app/scripts/*.py

EXPOSE 8090

ENTRYPOINT ["/app/insar-worker"]
