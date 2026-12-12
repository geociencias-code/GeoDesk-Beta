import React, { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { CircleMarker, MapContainer, TileLayer, Tooltip as LeafletTooltip } from 'react-leaflet';
import { ArrowRight, Compass, Layers, Radar, ShieldAlert } from 'lucide-react';
import { toast } from 'sonner';
import {
  fetchOverview,
  type OverviewResponse,
  type ProjectionMode,
  type SparkPoint,
  type VolcanoOverviewItem,
} from '../../services/api';
import { KpiCard } from '../../components/observatory/KpiCard';
import { StatusBadge } from '../../components/observatory/StatusBadge';
import {
  directionGlyph,
  formatSigned,
  valueToneColor,
  VOLCANO_COLORS,
} from '../../components/observatory/colormap';

const MiniSparkline: React.FC<{ points?: SparkPoint[]; color?: string }> = ({
  points,
  color = '#ef4444',
}) => {
  if (!points || points.length < 2) {
    return <div style={{ height: 42, fontSize: '0.72rem', color: '#71717a' }}>Sin serie</div>;
  }
  const vals = points.map((p) => p.value);
  const min = Math.min(...vals);
  const max = Math.max(...vals);
  const span = Math.max(1e-3, max - min);
  const w = 240;
  const h = 42;
  const padY = 5;

  const coords = points.map((pt, i) => {
    const x = (i / (points.length - 1)) * w;
    const y = h - padY - ((pt.value - min) / span) * (h - 2 * padY);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });

  const zeroY =
    min <= 0 && max >= 0
      ? h - padY - ((0 - min) / span) * (h - 2 * padY)
      : null;

  return (
    <svg
      viewBox={`0 0 ${w} ${h}`}
      style={{ width: '100%', height: 42, display: 'block' }}
      aria-hidden="true"
    >
      {zeroY !== null && (
        <line
          x1={0}
          x2={w}
          y1={zeroY}
          y2={zeroY}
          stroke="rgba(255,255,255,0.14)"
          strokeDasharray="3 3"
          strokeWidth={1}
        />
      )}
      <polyline
        fill="none"
        stroke={color}
        strokeWidth={2}
        strokeLinecap="round"
        strokeLinejoin="round"
        points={coords.join(' ')}
      />
    </svg>
  );
};

export const OverviewPage: React.FC = () => {
  const navigate = useNavigate();
  const [projection, setProjection] = useState<ProjectionMode>('los');
  const [data, setData] = useState<OverviewResponse | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    fetchOverview(projection)
      .then((res) => {
        if (active) setData(res);
      })
      .catch((err) => {
        console.error(err);
        if (active) toast.error('No se pudo cargar el resumen nacional InSAR.');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [projection]);

  const summary = data?.summary;
  const volcanoes: VolcanoOverviewItem[] = data?.volcanoes ?? [];

  return (
    <div>
      {/* Hero estilo Monitoreo SV */}
      <section className="obs-hero">
        <div className="obs-hero__eyebrow">
          <span aria-hidden="true" />
          Instituto de Geociencias · Universidad de El Salvador
        </div>

        <h1 className="obs-hero__title">
          Monitoreo Geodésico InSAR en <span>Tiempo Real</span>
        </h1>

        <p className="obs-hero__subtitle">
          Observatorio satelital de deformación superficial sobre la cadena volcánica de El
          Salvador (2024–2026). Análisis interferométrico multi-anual Sentinel-1 con corrección
          troposférica ERA5.
        </p>

        <div className="obs-hero__actions">
          <Link to="/volcan/santa_ana" className="obs-btn obs-btn--primary">
            <span>Explorar Datos por Volcán</span>
            <ArrowRight size={16} />
          </Link>
          <Link to="/metodologia" className="obs-btn obs-btn--secondary">
            <span>Conocer Metodología</span>
          </Link>
        </div>
      </section>

      {/* Banda de telemetría nacional */}
      <section className="obs-telemetry-strip" aria-label="Resumen operativo nacional">
        <KpiCard
          label="Volcanes Activos"
          value={`${summary?.volcanoes_active ?? 5} / ${summary?.total_volcanoes ?? 5}`}
          sub="Cobertura continua El Salvador"
          icon={<Radar size={14} color="#ef4444" />}
        />
        <KpiCard
          label="Épocas Radar"
          value={summary ? `${summary.max_epochs} fechas` : '—'}
          sub="Serie continua 2024–2026"
        />
        <KpiCard
          label="Última Adquisición"
          value={summary?.latest_date ?? '—'}
          sub="Sentinel-1 A / C / D"
        />
        <KpiCard
          label="Mediciones Totales"
          value={
            summary
              ? `${(summary.total_measurements / 1_000_000).toFixed(2)} M`
              : '—'
          }
          sub="Píxeles (~80 m) georreferenciados"
        />
        <KpiCard
          label="Geometría Orbital"
          value={`T${summary?.track ?? 128} · F${summary?.frame ?? 547}`}
          sub="Descendente LOS (~39° inc.)"
          icon={<Compass size={14} color="#a1a1aa" />}
        />
      </section>

      {/* Selector de proyección + Mapa nacional */}
      <section className="obs-overview-layout">
        <div className="obs-card">
          <div className="obs-panel-head">
            <h2>
              <Layers size={17} color="#ef4444" />
              <span>Mapa Geodésico Nacional · Cadena Volcánica</span>
            </h2>

            <div className="obs-segmented" role="group" aria-label="Proyección de deformación">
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
          </div>

          {projection === 'vertical' && (
            <div className="obs-warning-note">
              Proyección vertical aproximada (d<sub>LOS</sub> / cos θ con θ por píxel): asume
              desplazamiento horizontal despreciable. Útil para comparar fuentes centrales
              profundas; validar siempre contra LOS original en laderas.
            </div>
          )}

          <div className="obs-map-box" style={{ height: 340 }}>
            <MapContainer
              center={[13.68, -88.96]}
              zoom={9}
              scrollWheelZoom={false}
              style={{ width: '100%', height: '100%' }}
            >
              <TileLayer
                url="https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}"
                attribution="Tiles &copy; Esri"
                maxNativeZoom={16}
              />
              <TileLayer
                url="https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}"
                attribution=""
                maxNativeZoom={16}
                opacity={0.75}
              />
              {volcanoes.map((v) => {
                const col = VOLCANO_COLORS[v.id] ?? '#ef4444';
                return (
                  <CircleMarker
                    key={v.id}
                    center={[v.lat, v.lon]}
                    radius={11}
                    pathOptions={{
                      color: '#ffffff',
                      weight: 2,
                      fillColor: col,
                      fillOpacity: 0.85,
                    }}
                    eventHandlers={{
                      click: () => navigate(`/volcan/${v.id}`),
                    }}
                  >
                    <LeafletTooltip direction="top" offset={[0, -8]}>
                      <div style={{ fontWeight: 700 }}>{v.name}</div>
                      <div>
                        Cráter: {directionGlyph(v.crater_velocity_mm_yr)}{' '}
                        {formatSigned(v.crater_velocity_mm_yr, 1, 'mm/año')}
                      </div>
                      <div>
                        Acumulado: {formatSigned(v.crater_cumulative_mm, 1, 'mm')}
                      </div>
                    </LeafletTooltip>
                  </CircleMarker>
                );
              })}
            </MapContainer>
          </div>
        </div>

        {/* Tarjetas por volcán */}
        <div>
          <div className="obs-panel-head" style={{ marginBottom: 14 }}>
            <h2>Volcanes Monitoreados</h2>
            <Link to="/comparar" className="obs-pill">
              <span>Abrir tabla comparativa</span>
              <ArrowRight size={13} />
            </Link>
          </div>

          {loading && !data ? (
            <div className="obs-volcano-grid">
              {[0, 1, 2, 3, 4].map((idx) => (
                <div key={idx} className="obs-skeleton" style={{ height: 220 }} />
              ))}
            </div>
          ) : (
            <div className="obs-volcano-grid">
              {volcanoes.map((v) => {
                const accent = VOLCANO_COLORS[v.id] ?? '#ef4444';
                return (
                  <article
                    key={v.id}
                    className="obs-card obs-card--interactive obs-vcard"
                    onClick={() => navigate(`/volcan/${v.id}`)}
                    role="button"
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        navigate(`/volcan/${v.id}`);
                      }
                    }}
                  >
                    <div className="obs-vcard__head">
                      <div className="obs-vcard__eyebrow">
                        <StatusBadge status={v.status} />
                        <span className="mono" style={{ fontSize: '0.73rem', color: 'var(--text-muted)' }}>
                          {v.summit_elevation_m} m s.n.m.
                        </span>
                      </div>
                      <div>
                        <h3 className="obs-vcard__name">{v.name}</h3>
                        <div className="obs-vcard__meta">
                          {v.volcano_type} · {v.region}
                        </div>
                      </div>
                    </div>

                    <div className="obs-vcard__metrics">
                      <div>
                        <div className="obs-vcard__metric-label">Tasa Cráter</div>
                        <div
                          className="obs-vcard__metric-val"
                          style={{ color: valueToneColor(v.crater_velocity_mm_yr) }}
                        >
                          {directionGlyph(v.crater_velocity_mm_yr)}{' '}
                          {formatSigned(v.crater_velocity_mm_yr, 1)}
                        </div>
                        <div style={{ fontSize: '0.68rem', color: 'var(--text-faint)' }}>
                          mm/año
                        </div>
                      </div>

                      <div>
                        <div className="obs-vcard__metric-label">Acumulado 3a</div>
                        <div
                          className="obs-vcard__metric-val"
                          style={{ color: valueToneColor(v.crater_cumulative_mm) }}
                        >
                          {formatSigned(v.crater_cumulative_mm, 1)}
                        </div>
                        <div style={{ fontSize: '0.68rem', color: 'var(--text-faint)' }}>
                          mm netos
                        </div>
                      </div>

                      <div>
                        <div className="obs-vcard__metric-label">Rango P05–P95</div>
                        <div className="obs-vcard__metric-val" style={{ fontSize: '0.84rem' }}>
                          {formatSigned(v.p05_velocity_mm_yr, 0)} /{' '}
                          {formatSigned(v.p95_velocity_mm_yr, 0)}
                        </div>
                        <div style={{ fontSize: '0.68rem', color: 'var(--text-faint)' }}>
                          mm/año
                        </div>
                      </div>
                    </div>

                    <MiniSparkline points={v.sparkline} color={accent} />

                    <div className="obs-vcard__foot">
                      <span className="mono">
                        {v.n_epochs} épocas · {v.last_date ?? '—'}
                      </span>
                      <span style={{ color: '#f87171', fontWeight: 600, display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                        Explorar <ArrowRight size={13} />
                      </span>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </section>

      {/* Nota científica + Instituciones colaboradoras */}
      <section className="obs-card" style={{ marginTop: 10 }}>
        <div
          style={{
            display: 'flex',
            alignItems: 'flex-start',
            justifyContent: 'space-between',
            gap: 16,
            flexWrap: 'wrap',
          }}
        >
          <div style={{ maxWidth: 680 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
              <ShieldAlert size={16} color="#ef4444" />
              <strong style={{ fontSize: '0.92rem' }}>Alcance Científico del Observatorio</strong>
            </div>
            <p style={{ fontSize: '0.83rem', color: 'var(--text-muted)' }}>
              Las etiquetas geodésicas (<em>Estable</em>, <em>Tendencia sostenida</em>,{' '}
              <em>Cambio de tasa reciente</em>) describen únicamente la pendiente estadística de la
              deformación satelital. No representan niveles de alerta volcánica ni avisos oficiales de
              Protección Civil.
            </p>
          </div>

          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'center' }}>
            <span className="obs-pill">Universidad de El Salvador</span>
            <span className="obs-pill">Proyecto SATREPS</span>
            <span className="obs-pill">ESA Copernicus Sentinel-1</span>
          </div>
        </div>
      </section>
    </div>
  );
};
