import React, { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { ArrowUpDown, GitCompare, ShieldCheck } from 'lucide-react';
import { toast } from 'sonner';
import {
  fetchComparison,
  type CompareResponse,
  type CompareRow,
  type ProjectionMode,
  type SeriesPreset,
} from '../../services/api';
import { StatusBadge } from '../../components/observatory/StatusBadge';
import {
  directionGlyph,
  formatSigned,
  valueToneColor,
  VOLCANO_COLORS,
} from '../../components/observatory/colormap';

const ALL_VOLCANOES: Array<{ id: string; label: string }> = [
  { id: 'santa_ana', label: 'Santa Ana' },
  { id: 'san_salvador', label: 'San Salvador' },
  { id: 'san_vicente', label: 'San Vicente' },
  { id: 'san_miguel', label: 'San Miguel' },
  { id: 'ilopango', label: 'Ilopango' },
];

type SortKey =
  | 'short_name'
  | 'summit_elevation_m'
  | 'velocity_mm_yr'
  | 'cumulative_mm'
  | 'delta_rate_mm_yr'
  | 'annual_amplitude_mm'
  | 'residual_rmse_mm'
  | 'r2';

export const ComparePage: React.FC = () => {
  const [selected, setSelected] = useState<string[]>(ALL_VOLCANOES.map((v) => v.id));
  const [mode, setMode] = useState<SeriesPreset>('crater');
  const [projection, setProjection] = useState<ProjectionMode>('los');
  const [minCoherence, setMinCoherence] = useState<number>(0);
  const [debouncedCoh, setDebouncedCoh] = useState<number>(0);
  const [data, setData] = useState<CompareResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [sortKey, setSortKey] = useState<SortKey>('velocity_mm_yr');
  const [sortAsc, setSortAsc] = useState<boolean>(false);

  useEffect(() => {
    const t = window.setTimeout(() => setDebouncedCoh(minCoherence), 160);
    return () => window.clearTimeout(t);
  }, [minCoherence]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    fetchComparison({
      volcanoes: selected,
      mode,
      projection,
      min_coherence: debouncedCoh,
    })
      .then((res) => {
        if (active) setData(res);
      })
      .catch((err) => {
        console.error(err);
        if (active) toast.error('No se pudo cargar la comparativa multi-volcán.');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selected, mode, projection, debouncedCoh]);

  const toggleVolcano = (id: string) => {
    setSelected((prev) => {
      if (prev.includes(id)) {
        return prev.length > 1 ? prev.filter((x) => x !== id) : prev;
      }
      return [...prev, id];
    });
  };

  const handleSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortAsc((a) => !a);
    } else {
      setSortKey(key);
      setSortAsc(false);
    }
  };

  const sortedRows = useMemo<CompareRow[]>(() => {
    const rows = [...(data?.rows ?? [])];
    rows.sort((a, b) => {
      const av = a[sortKey];
      const bv = b[sortKey];
      if (typeof av === 'string' && typeof bv === 'string') {
        return sortAsc ? av.localeCompare(bv) : bv.localeCompare(av);
      }
      const an = typeof av === 'number' ? av : -Infinity;
      const bn = typeof bv === 'number' ? bv : -Infinity;
      return sortAsc ? an - bn : bn - an;
    });
    return rows;
  }, [data, sortKey, sortAsc]);

  const yearMarkers = useMemo(() => {
    if (!data?.timeline.length) return [];
    return ['2025-01-01', '2026-01-01']
      .map((target) => {
        const hit = data.timeline.find((row) => String(row.date ?? '') >= target);
        return hit ? { x: String(hit.date), label: target.slice(0, 4) } : null;
      })
      .filter((x): x is { x: string; label: string } => x !== null);
  }, [data]);

  const s1Band = useMemo(() => {
    if (!data?.timeline.length) return null;
    const startHit = data.timeline.find((r) => String(r.date ?? '') >= '2026-05-15');
    const endHits = data.timeline.filter((r) => String(r.date ?? '') <= '2026-08-15');
    const endHit = endHits.length ? endHits[endHits.length - 1] : null;
    if (!startHit || !endHit || String(startHit.date) > String(endHit.date)) return null;
    return { x1: String(startHit.date), x2: String(endHit.date) };
  }, [data]);

  return (
    <div>
      <header className="obs-detail-header">
        <div>
          <h1 className="obs-detail-header__title">Comparativa Multi-Volcán (2024–2026)</h1>
          <p className="obs-detail-header__sub">
            Superposición sincronizada de series temporales e indicadores geodésicos de los cinco
            edificios volcánicos monitoreados en El Salvador.
          </p>
        </div>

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
      </header>

      {/* Controles de filtrado */}
      <section className="obs-card" style={{ marginBottom: 18 }}>
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            flexWrap: 'wrap',
            gap: 14,
          }}
        >
          <div>
            <div style={{ fontSize: '0.74rem', fontWeight: 700, color: 'var(--text-muted)', marginBottom: 6, textTransform: 'uppercase' }}>
              Volcanes visibles
            </div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              {ALL_VOLCANOES.map((v) => {
                const active = selected.includes(v.id);
                const dotColor = VOLCANO_COLORS[v.id] ?? '#ef4444';
                return (
                  <button
                    key={v.id}
                    type="button"
                    className={`obs-pill ${active ? 'obs-pill--active' : ''}`}
                    onClick={() => toggleVolcano(v.id)}
                  >
                    <span
                      style={{
                        width: 8,
                        height: 8,
                        borderRadius: 999,
                        background: dotColor,
                      }}
                    />
                    <span>{v.label}</span>
                  </button>
                );
              })}
            </div>
          </div>

          <div>
            <div style={{ fontSize: '0.74rem', fontWeight: 700, color: 'var(--text-muted)', marginBottom: 6, textTransform: 'uppercase' }}>
              Zona estadística
            </div>
            <div className="obs-segmented">
              {[
                { id: 'crater', label: 'Cráter' },
                { id: 'p95', label: 'Inflación P95' },
                { id: 'p05', label: 'Subsidencia P05' },
                { id: 'mean', label: 'Media Edificio' },
              ].map((m) => (
                <button
                  key={m.id}
                  type="button"
                  className={mode === m.id ? 'is-active' : ''}
                  onClick={() => setMode(m.id as SeriesPreset)}
                >
                  {m.label}
                </button>
              ))}
            </div>
          </div>

          <div style={{ minWidth: 190 }}>
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                fontSize: '0.74rem',
                fontWeight: 700,
                color: 'var(--text-muted)',
                marginBottom: 6,
                textTransform: 'uppercase',
              }}
            >
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                <ShieldCheck size={12} color="#10b981" /> Coherencia mín.
              </span>
              <span className="mono">{minCoherence.toFixed(2)}</span>
            </div>
            <input
              type="range"
              min={0}
              max={0.85}
              step={0.05}
              value={minCoherence}
              onChange={(e) => setMinCoherence(Number(e.target.value))}
              style={{ width: '100%', accentColor: '#ef4444' }}
            />
          </div>
        </div>
      </section>

      {/* Gráfica sincronizada */}
      <section className="obs-card" style={{ marginBottom: 18 }}>
        <div className="obs-panel-head">
          <h2>
            <GitCompare size={17} color="#ef4444" />
            <span>Series Temporales Sincronizadas ({projection === 'vertical' ? 'Vertical aprox.' : 'LOS'})</span>
          </h2>
        </div>

        <div style={{ width: '100%', height: 360 }}>
          {loading && !data ? (
            <div className="obs-skeleton" style={{ width: '100%', height: '100%' }} />
          ) : (
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={data?.timeline ?? []} margin={{ top: 14, right: 16, left: -4, bottom: 4 }}>
                <CartesianGrid stroke="rgba(255,255,255,0.06)" strokeDasharray="3 3" />
                <XAxis
                  dataKey="date"
                  tick={{ fill: '#a1a1aa', fontSize: 11 }}
                  tickLine={false}
                  minTickGap={38}
                />
                <YAxis
                  tick={{ fill: '#a1a1aa', fontSize: 11 }}
                  tickLine={false}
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
                  formatter={(v: unknown, name: unknown) => {
                    const found = ALL_VOLCANOES.find((item) => item.id === String(name));
                    const num = typeof v === 'number' ? v : Number(v);
                    return [formatSigned(num, 1, 'mm'), found?.label ?? String(name)];
                  }}
                />
                <Legend
                  formatter={(v) => {
                    const found = ALL_VOLCANOES.find((item) => item.id === String(v));
                    return found?.label ?? v;
                  }}
                />
                <ReferenceLine y={0} stroke="rgba(255,255,255,0.22)" />
                {s1Band && (
                  <ReferenceArea
                    x1={s1Band.x1}
                    x2={s1Band.x2}
                    fill="rgba(56, 189, 248, 0.08)"
                  />
                )}
                {yearMarkers.map((ym) => (
                  <ReferenceLine
                    key={ym.label}
                    x={ym.x}
                    stroke="rgba(255,255,255,0.2)"
                    strokeDasharray="4 4"
                    label={{ value: ym.label, position: 'insideTopLeft', fill: '#a1a1aa', fontSize: 11 }}
                  />
                ))}
                {selected.map((vid) => (
                  <Line
                    key={vid}
                    type="monotone"
                    dataKey={vid}
                    stroke={VOLCANO_COLORS[vid] ?? '#ef4444'}
                    strokeWidth={2.2}
                    dot={false}
                    isAnimationActive={false}
                    connectNulls
                  />
                ))}
              </LineChart>
            </ResponsiveContainer>
          )}
        </div>
      </section>

      {/* Tabla comparativa ordenable */}
      <section aria-label="Tabla comparativa de métricas geodésicas">
        <div className="obs-table-container">
          <table className="obs-table">
            <thead>
              <tr>
                {[
                  { key: 'short_name', label: 'Volcán' },
                  { key: 'summit_elevation_m', label: 'Cima (m)' },
                  { key: 'velocity_mm_yr', label: 'Tasa 3 años (mm/a)' },
                  { key: 'cumulative_mm', label: 'Acumulado (mm)' },
                  { key: 'delta_rate_mm_yr', label: 'Δ Tasa Reciente' },
                  { key: 'annual_amplitude_mm', label: 'Estacional (mm)' },
                  { key: 'residual_rmse_mm', label: 'RMSE (mm)' },
                  { key: 'r2', label: 'R²' },
                ].map((col) => (
                  <th key={col.key}>
                    <button type="button" onClick={() => handleSort(col.key as SortKey)}>
                      <span>{col.label}</span>
                      <ArrowUpDown size={11} />
                    </button>
                  </th>
                ))}
                <th>Estado Descriptivo</th>
              </tr>
            </thead>
            <tbody>
              {sortedRows.map((row) => (
                <tr key={row.id}>
                  <td>
                    <Link
                      to={`/volcan/${row.id}`}
                      style={{
                        color: '#fafafa',
                        fontWeight: 700,
                        display: 'inline-flex',
                        alignItems: 'center',
                        gap: 8,
                      }}
                    >
                      <span
                        style={{
                          width: 9,
                          height: 9,
                          borderRadius: 999,
                          background: VOLCANO_COLORS[row.id] ?? '#ef4444',
                        }}
                      />
                      <span>{row.short_name}</span>
                    </Link>
                  </td>
                  <td>{row.summit_elevation_m.toLocaleString()}</td>
                  <td style={{ color: valueToneColor(row.velocity_mm_yr), fontWeight: 700 }}>
                    {directionGlyph(row.velocity_mm_yr)} {formatSigned(row.velocity_mm_yr, 1)}
                    {row.velocity_std_mm_yr !== null && (
                      <span style={{ color: 'var(--text-faint)', fontWeight: 400 }}>
                        {' '}
                        ±{row.velocity_std_mm_yr.toFixed(1)}
                      </span>
                    )}
                  </td>
                  <td style={{ color: valueToneColor(row.cumulative_mm), fontWeight: 600 }}>
                    {formatSigned(row.cumulative_mm, 1)}
                  </td>
                  <td>{formatSigned(row.delta_rate_mm_yr, 1, 'mm/a')}</td>
                  <td>
                    {row.annual_amplitude_mm !== null
                      ? `±${row.annual_amplitude_mm.toFixed(1)}`
                      : '—'}
                  </td>
                  <td>
                    {row.residual_rmse_mm !== null ? row.residual_rmse_mm.toFixed(1) : '—'}
                  </td>
                  <td>{row.r2 !== null ? row.r2.toFixed(2) : '—'}</td>
                  <td>
                    <StatusBadge status={row.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
};
