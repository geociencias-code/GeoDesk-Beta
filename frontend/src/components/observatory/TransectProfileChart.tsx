import React, { useMemo } from 'react';
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { Mountain, Route } from 'lucide-react';
import type { GridMetric, TransectOrientation, VolcanoTransectResponse } from '../../services/api';
import { formatSigned } from './colormap';

interface TransectProfileChartProps {
  data: VolcanoTransectResponse | null;
  loading: boolean;
  metric: GridMetric;
  orientation: TransectOrientation;
  onChangeOrientation: (o: TransectOrientation) => void;
  isPickingCustom: boolean;
  onTogglePickCustom: () => void;
}

export const TransectProfileChart: React.FC<TransectProfileChartProps> = ({
  data,
  loading,
  metric,
  orientation,
  onChangeOrientation,
  isPickingCustom,
  onTogglePickCustom,
}) => {
  const valueKey = metric === 'velocity' ? 'velocity_mm_yr' : 'cumulative_mm';
  const unit = metric === 'velocity' ? 'mm/año' : 'mm';

  const zeroX = useMemo(() => {
    if (!data?.signed_from_center || !data.samples.length) return null;
    let best = data.samples[0];
    for (const s of data.samples) {
      if (Math.abs(s.distance_km) < Math.abs(best.distance_km)) {
        best = s;
      }
    }
    return best.distance_km;
  }, [data]);

  const corr = data?.elevation_velocity_corr ?? null;
  const corrInterpretation = useMemo(() => {
    if (corr === null) return null;
    if (Math.abs(corr) >= 0.55) {
      return 'Correlación moderada/alta con topografía: posible fuente centrada en el edificio o señal troposférica remanente.';
    }
    if (Math.abs(corr) >= 0.3) {
      return 'Correlación débil con altura: patrón mixto edificio–flanco.';
    }
    return 'Independiente de la topografía: deformación localizada o flanco asimétrico.';
  }, [corr]);

  return (
    <section className="obs-card" aria-label="Perfil espacial por transecta">
      <div className="obs-panel-head">
        <h3>
          <Route size={16} color="#f59e0b" />
          <span>Perfil Espacial y Elevación Topográfica (DEM Fase 2)</span>
        </h3>

        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <div className="obs-segmented" role="group" aria-label="Orientación de transecta">
            <button
              type="button"
              className={orientation === 'we' ? 'is-active' : ''}
              onClick={() => onChangeOrientation('we')}
            >
              Oeste → Este
            </button>
            <button
              type="button"
              className={orientation === 'ns' ? 'is-active' : ''}
              onClick={() => onChangeOrientation('ns')}
            >
              Norte → Sur
            </button>
            <button
              type="button"
              className={orientation === 'custom' ? 'is-active' : ''}
              onClick={() => onChangeOrientation('custom')}
            >
              Libre (A → B)
            </button>
          </div>

          {orientation === 'custom' && (
            <button
              type="button"
              className={`obs-pill ${isPickingCustom ? 'obs-pill--active' : ''}`}
              onClick={onTogglePickCustom}
            >
              {isPickingCustom ? 'Clic 2 puntos en mapa…' : 'Trazar en mapa'}
            </button>
          )}
        </div>
      </div>

      {data && (
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 10,
            marginBottom: 10,
            fontSize: '0.78rem',
            color: 'var(--text-muted)',
          }}
        >
          <span className="mono">
            Longitud: {data.total_length_km.toFixed(1)} km · ({data.start.lat.toFixed(4)},{' '}
            {data.start.lon.toFixed(4)}) → ({data.end.lat.toFixed(4)}, {data.end.lon.toFixed(4)})
          </span>

          {corr !== null && (
            <span
              className="obs-pill"
              style={{ cursor: 'default', borderColor: 'rgba(167, 139, 250, 0.35)' }}
              title={corrInterpretation ?? undefined}
            >
              <Mountain size={13} color="#a78bfa" />
              <span>
                r(Elevación, Velocidad) = <strong className="mono">{corr.toFixed(2)}</strong>
              </span>
            </span>
          )}
        </div>
      )}

      <div style={{ width: '100%', height: 270 }}>
        {loading && !data ? (
          <div className="obs-skeleton" style={{ width: '100%', height: '100%' }} />
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={data?.samples ?? []} margin={{ top: 10, right: 12, left: -4, bottom: 4 }}>
              <CartesianGrid stroke="rgba(255,255,255,0.06)" strokeDasharray="3 3" />
              <XAxis
                dataKey="distance_km"
                tick={{ fill: '#a1a1aa', fontSize: 11 }}
                tickLine={false}
                axisLine={{ stroke: 'rgba(255,255,255,0.12)' }}
                tickFormatter={(v) => `${Number(v).toFixed(1)} km`}
                minTickGap={30}
              />
              <YAxis
                yAxisId="deform"
                tick={{ fill: '#f59e0b', fontSize: 11 }}
                tickLine={false}
                axisLine={{ stroke: 'rgba(255,255,255,0.12)' }}
                unit={` ${unit}`}
                width={72}
              />
              {data?.has_elevation && (
                <YAxis
                  yAxisId="elev"
                  orientation="right"
                  tick={{ fill: '#a78bfa', fontSize: 11 }}
                  tickLine={false}
                  axisLine={{ stroke: 'rgba(255,255,255,0.12)' }}
                  unit=" m"
                  width={62}
                />
              )}
              <Tooltip
                contentStyle={{
                  backgroundColor: 'rgba(9, 9, 11, 0.96)',
                  border: '1px solid rgba(255, 255, 255, 0.14)',
                  borderRadius: 12,
                  color: '#fafafa',
                  fontSize: 12,
                }}
                labelFormatter={(lbl) => `Distancia: ${Number(lbl).toFixed(2)} km`}
                formatter={(val: unknown, name: unknown) => {
                  const num = typeof val === 'number' ? val : Number(val);
                  if (name === 'height_m') {
                    return [`${Number.isFinite(num) ? num.toFixed(0) : '—'} m s.n.m.`, 'Elevación DEM'];
                  }
                  if (name === 'velocity_mm_yr') {
                    return [formatSigned(num, 1, 'mm/año'), 'Velocidad'];
                  }
                  if (name === 'cumulative_mm') {
                    return [formatSigned(num, 1, 'mm'), 'Acumulado'];
                  }
                  return [String(val), String(name)];
                }}
              />

              <ReferenceLine yAxisId="deform" y={0} stroke="rgba(255,255,255,0.22)" />
              {zeroX !== null && (
                <ReferenceLine
                  yAxisId="deform"
                  x={zeroX}
                  stroke="#ef4444"
                  strokeDasharray="4 4"
                  label={{
                    value: 'Cráter (0 km)',
                    position: 'insideTop',
                    fill: '#f87171',
                    fontSize: 11,
                  }}
                />
              )}

              {data?.has_elevation && (
                <Area
                  yAxisId="elev"
                  type="monotone"
                  dataKey="height_m"
                  stroke="rgba(167, 139, 250, 0.55)"
                  strokeWidth={1.5}
                  fill="rgba(167, 139, 250, 0.14)"
                  dot={false}
                  isAnimationActive={false}
                  connectNulls
                />
              )}

              <Line
                yAxisId="deform"
                type="monotone"
                dataKey={valueKey}
                stroke="#f59e0b"
                strokeWidth={2.4}
                dot={false}
                isAnimationActive={false}
                connectNulls
              />
            </ComposedChart>
          </ResponsiveContainer>
        )}
      </div>

      {corrInterpretation && (
        <div style={{ marginTop: 8, fontSize: '0.76rem', color: 'var(--text-muted)' }}>
          {corrInterpretation}
        </div>
      )}
    </section>
  );
};
