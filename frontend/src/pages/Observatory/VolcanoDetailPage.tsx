import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Navigate, useParams } from 'react-router-dom';
import { Download, MapPin } from 'lucide-react';
import { toast } from 'sonner';
import {
  buildExportUrl,
  fetchVolcanoGrid,
  fetchVolcanoTimeseries,
  fetchVolcanoTransect,
  type GridMetric,
  type ProjectionMode,
  type SeriesPreset,
  type TransectOrientation,
  type VolcanoGridResponse,
  type VolcanoTimeseriesResponse,
  type VolcanoTransectResponse,
} from '../../services/api';
import { KpiCard } from '../../components/observatory/KpiCard';
import { StatusBadge } from '../../components/observatory/StatusBadge';
import {
  directionGlyph,
  formatSigned,
  valueToneColor,
} from '../../components/observatory/colormap';
import {
  InSARRasterMap,
  type MapClickMode,
} from '../../components/observatory/InSARRasterMap';
import { DecomposedSeriesChart } from '../../components/observatory/DecomposedSeriesChart';
import { TransectProfileChart } from '../../components/observatory/TransectProfileChart';

const KNOWN_VOLCANOES = new Set([
  'santa_ana',
  'san_salvador',
  'san_miguel',
  'san_vicente',
  'ilopango',
]);

export const VolcanoDetailPage: React.FC = () => {
  const { volcanoId } = useParams<{ volcanoId: string }>();
  const validId = volcanoId && KNOWN_VOLCANOES.has(volcanoId) ? volcanoId : null;

  const [metric, setMetric] = useState<GridMetric>('velocity');
  const [period, setPeriod] = useState<string>('all');
  const [projection, setProjection] = useState<ProjectionMode>('los');
  const [minCoherence, setMinCoherence] = useState<number>(0);
  const [debouncedCoh, setDebouncedCoh] = useState<number>(0);

  const [preset, setPreset] = useState<SeriesPreset>('crater');
  const [radiusM, setRadiusM] = useState<number>(1000);
  const [pointA, setPointA] = useState<{ lat: number; lon: number } | null>(null);
  const [diffEnabled, setDiffEnabled] = useState<boolean>(false);
  const [refPoint, setRefPoint] = useState<{ lat: number; lon: number } | null>(null);
  const [clickMode, setClickMode] = useState<MapClickMode>('pointA');

  const [transectOrient, setTransectOrient] = useState<TransectOrientation>('we');
  const [customStart, setCustomStart] = useState<{ lat: number; lon: number } | null>(null);
  const [customEnd, setCustomEnd] = useState<{ lat: number; lon: number } | null>(null);
  const [customDraftStart, setCustomDraftStart] = useState<{ lat: number; lon: number } | null>(
    null,
  );

  const [grid, setGrid] = useState<VolcanoGridResponse | null>(null);
  const [gridLoading, setGridLoading] = useState<boolean>(true);
  const [seriesData, setSeriesData] = useState<VolcanoTimeseriesResponse | null>(null);
  const [seriesLoading, setSeriesLoading] = useState<boolean>(true);
  const [transectData, setTransectData] = useState<VolcanoTransectResponse | null>(null);
  const [transectLoading, setTransectLoading] = useState<boolean>(true);

  // Reiniciar estado de selección al cambiar de volcán
  useEffect(() => {
    setPeriod('all');
    setPreset('crater');
    setRadiusM(1000);
    setPointA(null);
    setDiffEnabled(false);
    setRefPoint(null);
    setClickMode('pointA');
    setTransectOrient('we');
    setCustomStart(null);
    setCustomEnd(null);
    setCustomDraftStart(null);
  }, [validId]);

  // Debounce ligero para slider de coherencia Fase 2
  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedCoh(minCoherence), 160);
    return () => window.clearTimeout(timer);
  }, [minCoherence]);

  // Cargar malla raster del mapa
  useEffect(() => {
    if (!validId) return;
    let active = true;
    setGridLoading(true);
    fetchVolcanoGrid(validId, {
      metric,
      period,
      projection,
      min_coherence: debouncedCoh,
    })
      .then((res) => {
        if (active) setGrid(res);
      })
      .catch((err) => {
        console.error(err);
        if (active) toast.error('No se pudo cargar la malla espacial del volcán.');
      })
      .finally(() => {
        if (active) setGridLoading(false);
      });
    return () => {
      active = false;
    };
  }, [validId, metric, period, projection, debouncedCoh]);

  // Cargar serie temporal descompuesta
  useEffect(() => {
    if (!validId) return;
    let active = true;
    setSeriesLoading(true);
    fetchVolcanoTimeseries(validId, {
      mode: preset,
      lat: preset === 'pixel' ? pointA?.lat : undefined,
      lon: preset === 'pixel' ? pointA?.lon : undefined,
      radius_m: preset === 'pixel' || preset === 'crater' ? radiusM : undefined,
      ref_lat: diffEnabled ? refPoint?.lat : undefined,
      ref_lon: diffEnabled ? refPoint?.lon : undefined,
      ref_radius_m: diffEnabled ? 500 : undefined,
      period,
      projection,
      min_coherence: debouncedCoh,
    })
      .then((res) => {
        if (active) setSeriesData(res);
      })
      .catch((err) => {
        console.error(err);
        if (active) toast.error('No se pudo calcular la serie temporal.');
      })
      .finally(() => {
        if (active) setSeriesLoading(false);
      });
    return () => {
      active = false;
    };
  }, [
    validId,
    preset,
    pointA,
    radiusM,
    diffEnabled,
    refPoint,
    period,
    projection,
    debouncedCoh,
  ]);

  // Cargar perfil espacial por transecta
  useEffect(() => {
    if (!validId) return;
    let active = true;
    setTransectLoading(true);
    fetchVolcanoTransect(validId, {
      orientation: transectOrient,
      start_lat: transectOrient === 'custom' ? customStart?.lat : undefined,
      start_lon: transectOrient === 'custom' ? customStart?.lon : undefined,
      end_lat: transectOrient === 'custom' ? customEnd?.lat : undefined,
      end_lon: transectOrient === 'custom' ? customEnd?.lon : undefined,
      period,
      projection,
      min_coherence: debouncedCoh,
    })
      .then((res) => {
        if (active) setTransectData(res);
      })
      .catch((err) => {
        console.error(err);
        if (active) toast.error('No se pudo calcular la transecta espacial.');
      })
      .finally(() => {
        if (active) setTransectLoading(false);
      });
    return () => {
      active = false;
    };
  }, [validId, transectOrient, customStart, customEnd, period, projection, debouncedCoh]);

  const handleSelectPointA = useCallback((lat: number, lon: number) => {
    setPointA({ lat, lon });
    setPreset('pixel');
    setRadiusM((prev) => (prev === 1000 ? 500 : prev));
  }, []);

  const handleToggleDiff = useCallback(
    (enabled: boolean) => {
      setDiffEnabled(enabled);
      if (enabled && !refPoint && grid?.meta) {
        setRefPoint({
          lat: grid.meta.default_ref_lat,
          lon: grid.meta.default_ref_lon,
        });
      }
      if (!enabled && clickMode === 'pointB') {
        setClickMode('pointA');
      }
    },
    [refPoint, grid, clickMode],
  );

  const handleSelectPointB = useCallback((lat: number, lon: number) => {
    setRefPoint({ lat, lon });
    setDiffEnabled(true);
    setClickMode('pointA');
  }, []);

  const handleUseSuggestedRef = useCallback(() => {
    if (!grid?.meta) return;
    setRefPoint({
      lat: grid.meta.default_ref_lat,
      lon: grid.meta.default_ref_lon,
    });
    setDiffEnabled(true);
    setClickMode('pointA');
  }, [grid]);

  const handleChangeOrientation = useCallback(
    (orient: TransectOrientation) => {
      setTransectOrient(orient);
      if (orient !== 'custom' && clickMode === 'transect') {
        setClickMode('pointA');
      }
    },
    [clickMode],
  );

  const handleAddCustomTransectPoint = useCallback(
    (lat: number, lon: number) => {
      if (!customDraftStart) {
        setCustomDraftStart({ lat, lon });
        toast.info('Inicio fijado. Haz clic en el punto final de la transecta.');
      } else {
        setCustomStart(customDraftStart);
        setCustomEnd({ lat, lon });
        setCustomDraftStart(null);
        setTransectOrient('custom');
        setClickMode('pointA');
      }
    },
    [customDraftStart],
  );

  const availableYears = useMemo(() => {
    return grid?.meta.years_available ?? [2024, 2025, 2026];
  }, [grid]);

  if (!validId) {
    return <Navigate to="/volcan/santa_ana" replace />;
  }

  const meta = grid?.meta ?? seriesData?.meta;
  const st = seriesData?.stats;

  const csvHref = buildExportUrl(validId, {
    format: 'csv',
    mode: preset,
    lat: preset === 'pixel' ? pointA?.lat : undefined,
    lon: preset === 'pixel' ? pointA?.lon : undefined,
    radius_m: preset === 'pixel' || preset === 'crater' ? radiusM : undefined,
    ref_lat: diffEnabled ? refPoint?.lat : undefined,
    ref_lon: diffEnabled ? refPoint?.lon : undefined,
    ref_radius_m: diffEnabled ? 500 : undefined,
    period,
    projection,
    min_coherence: debouncedCoh,
  });

  const geojsonHref = buildExportUrl(validId, {
    format: 'geojson',
    period,
    projection,
    min_coherence: debouncedCoh,
  });

  const deltaColor =
    st?.delta_rate_mm_yr !== null && st?.delta_rate_mm_yr !== undefined
      ? Math.abs(st.delta_rate_mm_yr) >= 10
        ? '#f87171'
        : '#d4d4d8'
      : undefined;

  return (
    <div>
      {/* Encabezado del volcán + Exportación */}
      <header className="obs-detail-header">
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <h1 className="obs-detail-header__title">
              {meta?.name ?? validId}
            </h1>
            {st && <StatusBadge status={st.status} />}
          </div>
          <div className="obs-detail-header__sub">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <MapPin size={13} color="#ef4444" />
              {meta
                ? `${meta.lat.toFixed(4)}° N, ${meta.lon.toFixed(4)}° W · ${meta.summit_elevation_m} m s.n.m. · ${meta.region}`
                : 'Cargando metadatos…'}
            </span>
            <span className="mono">
              Track {meta?.track ?? 128} / Frame {meta?.frame ?? 547} Desc.
            </span>
          </div>
        </div>

        <div className="obs-detail-header__controls">
          <div className="obs-segmented" role="group" aria-label="Proyección">
            <button
              type="button"
              className={projection === 'los' ? 'is-active' : ''}
              onClick={() => setProjection('los')}
            >
              LOS Descendente
            </button>
            <button
              type="button"
              className={projection === 'vertical' ? 'is-active' : ''}
              onClick={() => setProjection('vertical')}
            >
              Vertical aprox.
            </button>
          </div>

          <a href={csvHref} download className="obs-btn obs-btn--secondary obs-btn--sm">
            <Download size={14} />
            <span>CSV Serie</span>
          </a>

          <a href={geojsonHref} download className="obs-btn obs-btn--primary obs-btn--sm">
            <Download size={14} />
            <span>GeoJSON Malla</span>
          </a>
        </div>
      </header>

      {projection === 'vertical' && (
        <div className="obs-warning-note">
          Proyección vertical aproximada (d<sub>LOS</sub> / cos θ): válida cuando la deformación es
          predominantemente vertical; las laderas pueden exhibir sesgo por componente horizontal
          Oeste–Este no observada con una sola órbita descendente.
        </div>
      )}

      {/* Tarjetas KPI geofísicas */}
      <section className="obs-kpi-grid" aria-label="Indicadores geodésicos del área seleccionada">
        <KpiCard
          label="Tasa Lineal (Serie)"
          value={
            st?.velocity_mm_yr !== null && st?.velocity_mm_yr !== undefined
              ? `${directionGlyph(st.velocity_mm_yr)} ${formatSigned(st.velocity_mm_yr, 1, 'mm/a')}`
              : '—'
          }
          sub={
            st?.velocity_std_mm_yr !== null && st?.velocity_std_mm_yr !== undefined
              ? `Incertidumbre ±${st.velocity_std_mm_yr.toFixed(1)} mm/año`
              : 'Ajuste OLS'
          }
          toneColor={valueToneColor(st?.velocity_mm_yr)}
        />

        <KpiCard
          label="Acumulado Neto"
          value={formatSigned(st?.cumulative_mm, 1, 'mm')}
          sub={`${st?.date_start ?? '—'} → ${st?.date_end ?? '—'}`}
          toneColor={valueToneColor(st?.cumulative_mm)}
        />

        <KpiCard
          label="Cambio Tasa Reciente"
          value={formatSigned(st?.delta_rate_mm_yr, 1, 'mm/a')}
          sub={`Reciente ${formatSigned(st?.vel_recent_mm_yr, 1)} vs Hist. ${formatSigned(st?.vel_historical_mm_yr, 1)}`}
          toneColor={deltaColor}
        />

        <KpiCard
          label="Amplitud Estacional"
          value={
            st?.annual_amplitude_mm !== null && st?.annual_amplitude_mm !== undefined
              ? `±${st.annual_amplitude_mm.toFixed(1)} mm`
              : '—'
          }
          sub="Ciclo anual hidrológico / troposférico"
        />

        <KpiCard
          label="Píxeles / Cobertura"
          value={
            grid
              ? `${grid.valid_pixels.toLocaleString()} px`
              : '—'
          }
          sub={
            grid
              ? `${grid.valid_pixel_pct}% tras coherencia ≥ ${minCoherence.toFixed(2)}`
              : 'Malla ~80 m'
          }
        />

        <KpiCard
          label="Última Época"
          value={st?.date_end ?? grid?.date_end ?? '—'}
          sub={`${st?.n_epochs ?? grid?.n_epochs ?? 0} adquisiciones radar`}
        />
      </section>

      {/* Workspace principal: Mapa raster a la izquierda + Serie descompuesta a la derecha */}
      <div className="obs-workspace-grid">
        <InSARRasterMap
          grid={grid}
          loading={gridLoading}
          metric={metric}
          onChangeMetric={setMetric}
          period={period}
          availableYears={availableYears}
          onChangePeriod={setPeriod}
          minCoherence={minCoherence}
          onChangeMinCoherence={setMinCoherence}
          pointA={pointA}
          radiusM={radiusM}
          diffEnabled={diffEnabled}
          refPoint={refPoint}
          clickMode={clickMode}
          onChangeClickMode={setClickMode}
          onSelectPointA={handleSelectPointA}
          onToggleDiff={handleToggleDiff}
          onSelectPointB={handleSelectPointB}
          onUseSuggestedRef={handleUseSuggestedRef}
          transectStart={transectData?.start ?? null}
          transectEnd={transectData?.end ?? null}
          onAddCustomTransectPoint={handleAddCustomTransectPoint}
        />

        <DecomposedSeriesChart
          data={seriesData}
          loading={seriesLoading}
          preset={preset}
          onChangePreset={(p) => {
            setPreset(p);
            if (p === 'crater') {
              setPointA(null);
              setRadiusM(1000);
            }
          }}
          radiusM={radiusM}
          onChangeRadiusM={setRadiusM}
          onResetPixel={() => {
            setPreset('crater');
            setPointA(null);
            setRadiusM(1000);
          }}
        />
      </div>

      {/* Perfil espacial / Transecta + Elevación DEM Fase 2 */}
      <TransectProfileChart
        data={transectData}
        loading={transectLoading}
        metric={metric}
        orientation={transectOrient}
        onChangeOrientation={handleChangeOrientation}
        isPickingCustom={clickMode === 'transect'}
        onTogglePickCustom={() => {
          setCustomDraftStart(null);
          setClickMode((m) => (m === 'transect' ? 'pointA' : 'transect'));
        }}
      />
    </div>
  );
};
