import React, { useMemo, useState } from 'react';
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Scatter,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { Activity, AlertTriangle, TrendingUp } from 'lucide-react';
import type { SeriesPreset, VolcanoTimeseriesResponse } from '../../services/api';
import { formatSigned } from './colormap';

interface DecomposedSeriesChartProps {
  data: VolcanoTimeseriesResponse | null;
  loading: boolean;
  preset: SeriesPreset;
  onChangePreset: (p: SeriesPreset) => void;
  radiusM: number;
  onChangeRadiusM: (r: number) => void;
  onResetPixel: () => void;
}

interface ChartRow {
  date: string;
  value: number | null;
  p25: number | null;
  p75: number | null;
  iqrBand: [number, number] | null;
  trend: number | null;
  model: number | null;
  seasonal: number | null;
  residual: number | null;
  anomalyValue: number | null;
  is_anomaly: boolean;
}

const PRESETS: Array<{ id: SeriesPreset; label: string }> = [
  { id: 'crater', label: 'Cráter (1 km)' },
  { id: 'p95', label: 'Máx. Inflación (P95)' },
  { id: 'p05', label: 'Máx. Subsidencia (P05)' },
  { id: 'mean', label: 'Media Edificio' },
];

const RADII = [80, 250, 500, 1000];

export const DecomposedSeriesChart: React.FC<DecomposedSeriesChartProps> = ({
  data,
  loading,
  preset,
  onChangePreset,
  radiusM,
  onChangeRadiusM,
  onResetPixel,
}) => {
  const [showIqr, setShowIqr] = useState(true);
  const [showTrend, setShowTrend] = useState(true);
  const [showSeasonal, setShowSeasonal] = useState(true);
  const [viewMode, setViewMode] = useState<'deformation' | 'residuals'>('deformation');

  const chartData = useMemo<ChartRow[]>(() => {
    if (!data?.series) return [];
    return data.series.map((pt) => {
      const hasBand = pt.p25 !== null && pt.p75 !== null;
      const targetVal = viewMode === 'residuals' ? pt.residual : pt.value;
      return {
        date: pt.date,
        value: pt.value,
        p25: pt.p25,
        p75: pt.p75,
        iqrBand: hasBand ? [pt.p25 as number, pt.p75 as number] : null,
        trend: pt.trend,
        model: pt.model,
        seasonal: pt.seasonal,
        residual: pt.residual,
        anomalyValue: pt.is_anomaly ? targetVal : null,
        is_anomaly: pt.is_anomaly,
      };
    });
  }, [data, viewMode]);

  const yearMarkers = useMemo(() => {
    if (!chartData.length || !data?.events) return [];
    return data.events
      .filter((ev) => ev.type === 'year_boundary' && ev.date)
      .map((ev) => {
        const match = chartData.find((r) => r.date >= (ev.date as string));
        return match ? { x: match.date, label: ev.label } : null;
      })
      .filter((m): m is { x: string; label: string } => m !== null);
  }, [chartData, data]);

  const s1TransitionBand = useMemo(() => {
    if (!chartData.length || !data?.events) return null;
    const ev = data.events.find((e) => e.type === 'constellation_transition');
    if (!ev?.start || !ev?.end) return null;
    const startRow = chartData.find((r) => r.date >= (ev.start as string));
    const endRows = chartData.filter((r) => r.date <= (ev.end as string));
    const endRow = endRows.length > 0 ? endRows[endRows.length - 1] : null;
    if (!startRow || !endRow || startRow.date > endRow.date) return null;
    return { x1: startRow.date, x2: endRow.date, label: 'S1A→S1D' };
  }, [chartData, data]);

  const sigma = data?.stats.residual_sigma_mm ?? 0;

  return (
    <section className="obs-card" aria-label="Serie temporal descompuesta">
      <div className="obs-panel-head">
        <h3>
          <TrendingUp size={16} color="#ef4444" />
          <span>Serie Temporal Descompuesta (mm)</span>
        </h3>

        <div className="obs-segmented" role="group" aria-label="Modo de gráfica">
          <button
            type="button"
            className={viewMode === 'deformation' ? 'is-active' : ''}
            onClick={() => setViewMode('deformation')}
          >
            Serie y Modelo
          </button>
          <button
            type="button"
            className={viewMode === 'residuals' ? 'is-active' : ''}
            onClick={() => setViewMode('residuals')}
          >
            Residuos (±2σ)
          </button>
        </div>
      </div>

      {/* Selectores rápidos de zona espacial */}
      <div className="obs-toolbar">
        {PRESETS.map((p) => (
          <button
            key={p.id}
            type="button"
            className={`obs-pill ${preset === p.id ? 'obs-pill--active' : ''}`}
            onClick={() => onChangePreset(p.id)}
          >
            {p.label}
          </button>
        ))}

        {preset === 'pixel' && (
          <button type="button" className="obs-pill obs-pill--active" onClick={onResetPixel}>
            Píxel seleccionado ✕
          </button>
        )}
      </div>

      {/* Información de selección + radio espacial + modo diferencial */}
      {data && (
        <div className="obs-banner-info">
          <div>
            <strong>{data.label}</strong>
            {data.differential && data.reference && (
              <span style={{ color: '#38bdf8', marginLeft: 8 }}>
                − Ref. B ({data.reference.lat.toFixed(4)}, {data.reference.lon.toFixed(4)})
              </span>
            )}
            <div style={{ fontSize: '0.73rem', color: 'var(--text-muted)', marginTop: 2 }} className="mono">
              {data.selection.n_pixels} px coherentes ·{' '}
              {data.selection.height_m !== null ? `${data.selection.height_m.toFixed(0)} m DEM · ` : ''}
              {data.selection.coherence !== null ? `Coh ${data.selection.coherence.toFixed(2)} · ` : ''}
              R² = {data.stats.r2 !== null ? data.stats.r2.toFixed(2) : '—'} · Estacionalidad{' '}
              {data.stats.annual_amplitude_mm !== null ? `±${data.stats.annual_amplitude_mm.toFixed(1)} mm` : 'N/D'}
            </div>
          </div>

          {(preset === 'pixel' || preset === 'crater') && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
              <span style={{ fontSize: '0.72rem', color: 'var(--text-muted)', marginRight: 2 }}>
                Radio:
              </span>
              {RADII.map((r) => (
                <button
                  key={r}
                  type="button"
                  className={`obs-pill ${radiusM === r ? 'obs-pill--active' : ''}`}
                  style={{ padding: '2px 7px', fontSize: '0.72rem' }}
                  onClick={() => onChangeRadiusM(r)}
                >
                  {r < 1000 ? `${r}m` : '1km'}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Toggles de capas */}
      {viewMode === 'deformation' && (
        <div className="obs-toolbar" style={{ marginBottom: 8 }}>
          <button
            type="button"
            className={`obs-pill ${showIqr ? 'obs-pill--active' : ''}`}
            onClick={() => setShowIqr((v) => !v)}
          >
            Banda P25–P75
          </button>
          <button
            type="button"
            className={`obs-pill ${showTrend ? 'obs-pill--active' : ''}`}
            onClick={() => setShowTrend((v) => !v)}
          >
            Tendencia lineal
          </button>
          {data?.stats.has_seasonal_fit && (
            <button
              type="button"
              className={`obs-pill ${showSeasonal ? 'obs-pill--active' : ''}`}
              onClick={() => setShowSeasonal((v) => !v)}
            >
              Modelo estacional
            </button>
          )}
          {data && data.stats.n_anomalies > 0 && (
            <span
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 5,
                fontSize: '0.75rem',
                color: '#fbbf24',
                marginLeft: 'auto',
              }}
            >
              <AlertTriangle size={13} />
              <span>{data.stats.n_anomalies} épocas fuera de ±2σ</span>
            </span>
          )}
        </div>
      )}

      <div style={{ width: '100%', height: 350 }}>
        {loading && !data ? (
          <div className="obs-skeleton" style={{ width: '100%', height: '100%' }} />
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={chartData} margin={{ top: 14, right: 16, left: -4, bottom: 4 }}>
              <CartesianGrid stroke="rgba(255,255,255,0.06)" strokeDasharray="3 3" />
              <XAxis
                dataKey="date"
                tick={{ fill: '#a1a1aa', fontSize: 11 }}
                tickLine={false}
                axisLine={{ stroke: 'rgba(255,255,255,0.12)' }}
                minTickGap={34}
              />
              <YAxis
                tick={{ fill: '#a1a1aa', fontSize: 11 }}
                tickLine={false}
                axisLine={{ stroke: 'rgba(255,255,255,0.12)' }}
                unit=" mm"
                width={60}
              />
              <Tooltip
                contentStyle={{
                  backgroundColor: 'rgba(9, 9, 11, 0.96)',
                  border: '1px solid rgba(255, 255, 255, 0.14)',
                  borderRadius: 12,
                  color: '#fafafa',
                  fontSize: 12,
                }}
                formatter={(val: unknown, name: unknown) => {
                  if (Array.isArray(val)) {
                    return [`${val[0]} a ${val[1]} mm`, 'P25–P75'];
                  }
                  const labelMap: Record<string, string> = {
                    value: 'Observado',
                    trend: 'Tendencia lineal',
                    model: 'Modelo lineal + estacional',
                    residual: 'Residuo',
                    anomalyValue: 'Anomalía (> ±2σ)',
                  };
                  const keyStr = String(name ?? '');
                  const num = typeof val === 'number' ? val : Number(val);
                  return [formatSigned(num, 2, 'mm'), labelMap[keyStr] ?? keyStr];
                }}
                labelFormatter={(lbl) => `Adquisición ${lbl}`}
              />

              <ReferenceLine y={0} stroke="rgba(255,255,255,0.22)" />

              {s1TransitionBand && (
                <ReferenceArea
                  x1={s1TransitionBand.x1}
                  x2={s1TransitionBand.x2}
                  fill="rgba(56, 189, 248, 0.08)"
                  strokeOpacity={0.3}
                  label={{
                    value: 'S1A→S1D',
                    position: 'insideTop',
                    fill: '#7dd3fc',
                    fontSize: 10,
                  }}
                />
              )}

              {yearMarkers.map((ym) => (
                <ReferenceLine
                  key={ym.label}
                  x={ym.x}
                  stroke="rgba(255,255,255,0.20)"
                  strokeDasharray="4 4"
                  label={{
                    value: ym.label,
                    position: 'insideTopLeft',
                    fill: '#a1a1aa',
                    fontSize: 11,
                  }}
                />
              ))}

              {viewMode === 'deformation' ? (
                <>
                  {showIqr && (
                    <Area
                      type="monotone"
                      dataKey="iqrBand"
                      stroke="none"
                      fill="rgba(239, 68, 68, 0.16)"
                      isAnimationActive={false}
                      connectNulls
                    />
                  )}
                  <Line
                    type="monotone"
                    dataKey="value"
                    stroke="#ef4444"
                    strokeWidth={2.2}
                    dot={{ r: 2.2, fill: '#ef4444', strokeWidth: 0 }}
                    activeDot={{ r: 5, fill: '#ffffff', stroke: '#ef4444', strokeWidth: 2 }}
                    isAnimationActive={false}
                    connectNulls
                  />
                  {showTrend && (
                    <Line
                      type="monotone"
                      dataKey="trend"
                      stroke="#f59e0b"
                      strokeWidth={1.8}
                      strokeDasharray="5 4"
                      dot={false}
                      isAnimationActive={false}
                      connectNulls
                    />
                  )}
                  {showSeasonal && data?.stats.has_seasonal_fit && (
                    <Line
                      type="monotone"
                      dataKey="model"
                      stroke="#38bdf8"
                      strokeWidth={1.7}
                      dot={false}
                      isAnimationActive={false}
                      connectNulls
                    />
                  )}
                  <Scatter
                    dataKey="anomalyValue"
                    fill="#fbbf24"
                    isAnimationActive={false}
                  />
                </>
              ) : (
                <>
                  {sigma > 0 && (
                    <ReferenceArea
                      y1={-2 * sigma}
                      y2={2 * sigma}
                      fill="rgba(16, 185, 129, 0.10)"
                    />
                  )}
                  <Line
                    type="monotone"
                    dataKey="residual"
                    stroke="#a78bfa"
                    strokeWidth={2}
                    dot={{ r: 2.5, fill: '#a78bfa', strokeWidth: 0 }}
                    isAnimationActive={false}
                    connectNulls
                  />
                  <Scatter
                    dataKey="anomalyValue"
                    fill="#ef4444"
                    isAnimationActive={false}
                  />
                </>
              )}
            </ComposedChart>
          </ResponsiveContainer>
        )}
      </div>

      {data && (
        <div
          style={{
            marginTop: 10,
            paddingTop: 10,
            borderTop: '1px solid rgba(255,255,255,0.07)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 8,
            fontSize: '0.75rem',
            color: 'var(--text-muted)',
          }}
        >
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
            <Activity size={13} color="#ef4444" />
            <span>
              Tasa histórica:{' '}
              <strong style={{ color: '#fafafa' }} className="mono">
                {formatSigned(data.stats.vel_historical_mm_yr, 1, 'mm/año')}
              </strong>{' '}
              · Tasa reciente:{' '}
              <strong style={{ color: '#fafafa' }} className="mono">
                {formatSigned(data.stats.vel_recent_mm_yr, 1, 'mm/año')}
              </strong>
            </span>
          </span>
          <span className="mono">
            RMSE residual: {data.stats.residual_rmse_mm !== null ? `${data.stats.residual_rmse_mm.toFixed(1)} mm` : '—'}
          </span>
        </div>
      )}
    </section>
  );
};
