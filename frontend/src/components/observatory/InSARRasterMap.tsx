import React, { useEffect, useMemo, useRef, useState } from 'react';
import L from 'leaflet';
import {
  Circle,
  ImageOverlay,
  MapContainer,
  Marker,
  Polyline,
  TileLayer,
  Tooltip as LeafletTooltip,
  useMap,
  useMapEvents,
} from 'react-leaflet';
import { Crosshair, Layers, ShieldCheck, SlidersHorizontal } from 'lucide-react';
import type { GridMetric, VolcanoGridResponse } from '../../services/api';
import { directionGlyph, formatSigned, valueToRgb } from './colormap';

export type MapClickMode = 'pointA' | 'pointB' | 'transect';

interface HoverReadout {
  lat: number;
  lon: number;
  value: number | null;
  height_m: number | null;
  coherence: number | null;
}

interface InSARRasterMapProps {
  grid: VolcanoGridResponse | null;
  loading: boolean;
  metric: GridMetric;
  onChangeMetric: (m: GridMetric) => void;
  period: string;
  availableYears: number[];
  onChangePeriod: (p: string) => void;
  minCoherence: number;
  onChangeMinCoherence: (c: number) => void;
  pointA: { lat: number; lon: number } | null;
  radiusM: number;
  diffEnabled: boolean;
  refPoint: { lat: number; lon: number } | null;
  clickMode: MapClickMode;
  onChangeClickMode: (m: MapClickMode) => void;
  onSelectPointA: (lat: number, lon: number) => void;
  onToggleDiff: (enabled: boolean) => void;
  onSelectPointB: (lat: number, lon: number) => void;
  onUseSuggestedRef: () => void;
  transectStart: { lat: number; lon: number } | null;
  transectEnd: { lat: number; lon: number } | null;
  onAddCustomTransectPoint: (lat: number, lon: number) => void;
}

const CRATER_ICON = L.divIcon({
  className: '',
  html: '<div class="obs-crater-pin"></div>',
  iconSize: [14, 14],
  iconAnchor: [7, 7],
});

const POINT_A_ICON = L.divIcon({
  className: '',
  html: '<div class="obs-point-pin obs-point-pin--a">A</div>',
  iconSize: [24, 24],
  iconAnchor: [12, 12],
});

const POINT_B_ICON = L.divIcon({
  className: '',
  html: '<div class="obs-point-pin obs-point-pin--b">B</div>',
  iconSize: [24, 24],
  iconAnchor: [12, 12],
});

const MapViewportController: React.FC<{
  volcano: string;
  bounds: [[number, number], [number, number]];
}> = ({ volcano, bounds }) => {
  const map = useMap();
  const lastVolcanoRef = useRef<string | null>(null);
  useEffect(() => {
    if (lastVolcanoRef.current === volcano) return;
    lastVolcanoRef.current = volcano;
    map.fitBounds(bounds, { padding: [14, 14], animate: false });
  }, [map, volcano, bounds]);
  return null;
};

const MapInteractionBridge: React.FC<{
  grid: VolcanoGridResponse | null;
  clickMode: MapClickMode;
  onSelectPointA: (lat: number, lon: number) => void;
  onSelectPointB: (lat: number, lon: number) => void;
  onAddCustomTransectPoint: (lat: number, lon: number) => void;
  onHover: (info: HoverReadout | null) => void;
}> = ({
  grid,
  clickMode,
  onSelectPointA,
  onSelectPointB,
  onAddCustomTransectPoint,
  onHover,
}) => {
  useMapEvents({
    click(e) {
      const { lat, lng } = e.latlng;
      if (clickMode === 'pointB') {
        onSelectPointB(lat, lng);
      } else if (clickMode === 'transect') {
        onAddCustomTransectPoint(lat, lng);
      } else {
        onSelectPointA(lat, lng);
      }
    },
    mousemove(e) {
      if (!grid || grid.rows < 2 || grid.cols < 2) {
        onHover(null);
        return;
      }
      const { lat, lng } = e.latlng;
      const [[latMin, lonMin], [latMax, lonMax]] = grid.bounds;
      if (lat < latMin || lat > latMax || lng < lonMin || lng > lonMax) {
        onHover(null);
        return;
      }
      const latTop = grid.lats_desc[0];
      const latBot = grid.lats_desc[grid.rows - 1];
      const lonLeft = grid.lons[0];
      const lonRight = grid.lons[grid.cols - 1];

      const rf =
        latTop !== latBot
          ? Math.round(((latTop - lat) / (latTop - latBot)) * (grid.rows - 1))
          : 0;
      const cf =
        lonRight !== lonLeft
          ? Math.round(((lng - lonLeft) / (lonRight - lonLeft)) * (grid.cols - 1))
          : 0;
      const r = Math.max(0, Math.min(grid.rows - 1, rf));
      const c = Math.max(0, Math.min(grid.cols - 1, cf));
      const idx = r * grid.cols + c;

      onHover({
        lat: grid.lats_desc[r],
        lon: grid.lons[c],
        value: grid.values[idx] ?? null,
        height_m: grid.height_m ? grid.height_m[idx] ?? null : null,
        coherence: grid.coherence ? grid.coherence[idx] ?? null : null,
      });
    },
    mouseout() {
      onHover(null);
    },
  });
  return null;
};

export const InSARRasterMap: React.FC<InSARRasterMapProps> = ({
  grid,
  loading,
  metric,
  onChangeMetric,
  period,
  availableYears,
  onChangePeriod,
  minCoherence,
  onChangeMinCoherence,
  pointA,
  radiusM,
  diffEnabled,
  refPoint,
  clickMode,
  onChangeClickMode,
  onSelectPointA,
  onToggleDiff,
  onSelectPointB,
  onUseSuggestedRef,
  transectStart,
  transectEnd,
  onAddCustomTransectPoint,
}) => {
  const [basemap, setBasemap] = useState<'dark' | 'satellite'>('dark');
  const [opacity, setOpacity] = useState<number>(0.82);
  const [stableThreshold, setStableThreshold] = useState<number>(0);
  const [hover, setHover] = useState<HoverReadout | null>(null);

  const vmax = useMemo(() => {
    return Math.max(10, grid?.stats.vmax_suggested ?? 50);
  }, [grid]);

  const rasterUrl = useMemo(() => {
    if (!grid || grid.rows <= 0 || grid.cols <= 0) return null;
    const canvas = document.createElement('canvas');
    canvas.width = grid.cols;
    canvas.height = grid.rows;
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;

    const img = ctx.createImageData(grid.cols, grid.rows);
    const data = img.data;
    const vals = grid.values;

    for (let i = 0; i < vals.length; i++) {
      const v = vals[i];
      const off = i * 4;
      if (v === null || !Number.isFinite(v) || Math.abs(v) < stableThreshold) {
        data[off + 3] = 0;
        continue;
      }
      const [r, g, b] = valueToRgb(v, vmax);
      data[off] = r;
      data[off + 1] = g;
      data[off + 2] = b;
      data[off + 3] = 235;
    }

    ctx.putImageData(img, 0, 0);
    return canvas.toDataURL('image/png');
  }, [grid, vmax, stableThreshold]);

  const defaultCenter: [number, number] = grid
    ? [grid.meta.lat, grid.meta.lon]
    : [13.7, -89.1];

  const effectivePointA = pointA ?? (grid ? { lat: grid.meta.lat, lon: grid.meta.lon } : null);
  const unitLabel = grid?.unit ?? (metric === 'velocity' ? 'mm/año' : 'mm');
  const thresholdMax = metric === 'velocity' ? 25 : 40;

  return (
    <section className="obs-card" aria-label="Mapa espacial InSAR">
      <div className="obs-panel-head">
        <h3>
          <Layers size={16} color="#ef4444" />
          <span>Mapa Espacial de Deformación ({grid?.cols ?? '—'}×{grid?.rows ?? '—'} px)</span>
        </h3>

        <div className="obs-segmented" role="group" aria-label="Métrica del mapa">
          <button
            type="button"
            className={metric === 'velocity' ? 'is-active' : ''}
            onClick={() => onChangeMetric('velocity')}
          >
            Velocidad (mm/año)
          </button>
          <button
            type="button"
            className={metric === 'cumulative' ? 'is-active' : ''}
            onClick={() => onChangeMetric('cumulative')}
          >
            Acumulado (mm)
          </button>
        </div>
      </div>

      <div className="obs-toolbar">
        <div className="obs-segmented" role="group" aria-label="Ventana temporal">
          <button
            type="button"
            className={period === 'all' ? 'is-active-neutral' : ''}
            onClick={() => onChangePeriod('all')}
          >
            2024–2026
          </button>
          {availableYears.map((yr) => (
            <button
              key={yr}
              type="button"
              className={period === String(yr) ? 'is-active-neutral' : ''}
              onClick={() => onChangePeriod(String(yr))}
            >
              {yr}
            </button>
          ))}
        </div>

        <div className="obs-segmented" role="group" aria-label="Mapa base">
          <button
            type="button"
            className={basemap === 'dark' ? 'is-active-neutral' : ''}
            onClick={() => setBasemap('dark')}
          >
            Oscuro
          </button>
          <button
            type="button"
            className={basemap === 'satellite' ? 'is-active-neutral' : ''}
            onClick={() => setBasemap('satellite')}
          >
            Satélite
          </button>
        </div>

        <button
          type="button"
          className={`obs-pill ${diffEnabled ? 'obs-pill--active' : ''}`}
          onClick={() => onToggleDiff(!diffEnabled)}
          title="Resta la deformación de un punto estable B para cancelar ruido atmosférico regional"
        >
          <Crosshair size={13} />
          <span>Diferencial (A − B)</span>
        </button>

        {diffEnabled && (
          <>
            <button
              type="button"
              className={`obs-pill ${clickMode === 'pointB' ? 'obs-pill--active' : ''}`}
              onClick={() => onChangeClickMode(clickMode === 'pointB' ? 'pointA' : 'pointB')}
            >
              {clickMode === 'pointB' ? 'Haz clic para fijar B…' : 'Elegir B en mapa'}
            </button>
            <button
              type="button"
              className="obs-pill"
              onClick={onUseSuggestedRef}
              title="Ubica B automáticamente en una zona periférica estable del edificio"
            >
              Ref. sugerida
            </button>
          </>
        )}
      </div>

      {clickMode !== 'pointA' && (
        <div className="obs-banner-info">
          <span>
            {clickMode === 'pointB'
              ? 'Modo selección Punto B activo: haz clic sobre terreno estable fuera del cráter.'
              : 'Modo trazo de transecta activo: haz clic en punto de inicio y fin sobre el mapa.'}
          </span>
          <button
            type="button"
            className="obs-pill"
            onClick={() => onChangeClickMode('pointA')}
          >
            Volver a inspección A
          </button>
        </div>
      )}

      <div className="obs-map-box">
        {loading && !grid ? (
          <div className="obs-skeleton" style={{ width: '100%', height: '100%' }} />
        ) : (
          <MapContainer
            center={defaultCenter}
            zoom={12}
            style={{ width: '100%', height: '100%', cursor: clickMode === 'pointA' ? 'crosshair' : 'pointer' }}
            scrollWheelZoom={true}
          >
            {basemap === 'dark' ? (
              <>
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
              </>
            ) : (
              <TileLayer
                url="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
                attribution="Tiles &copy; Esri"
              />
            )}

            {grid && (
              <>
                <MapViewportController volcano={grid.volcano} bounds={grid.bounds} />
                {rasterUrl && (
                  <ImageOverlay
                    url={rasterUrl}
                    bounds={grid.bounds}
                    opacity={opacity}
                    zIndex={260}
                  />
                )}
                <Marker position={[grid.meta.lat, grid.meta.lon]} icon={CRATER_ICON}>
                  <LeafletTooltip direction="top" offset={[0, -8]}>
                    {grid.meta.name} (Centro / Cráter)
                  </LeafletTooltip>
                </Marker>
              </>
            )}

            {pointA && (
              <>
                <Circle
                  center={[pointA.lat, pointA.lon]}
                  radius={radiusM}
                  pathOptions={{
                    color: '#ef4444',
                    weight: 2,
                    fillColor: '#ef4444',
                    fillOpacity: 0.12,
                  }}
                />
                <Marker position={[pointA.lat, pointA.lon]} icon={POINT_A_ICON}>
                  <LeafletTooltip direction="top" offset={[0, -10]}>
                    Punto A ({pointA.lat.toFixed(4)}, {pointA.lon.toFixed(4)}) · radio {radiusM} m
                  </LeafletTooltip>
                </Marker>
              </>
            )}

            {diffEnabled && refPoint && (
              <>
                <Circle
                  center={[refPoint.lat, refPoint.lon]}
                  radius={500}
                  pathOptions={{
                    color: '#38bdf8',
                    weight: 2,
                    fillColor: '#38bdf8',
                    fillOpacity: 0.12,
                    dashArray: '4 4',
                  }}
                />
                <Marker position={[refPoint.lat, refPoint.lon]} icon={POINT_B_ICON}>
                  <LeafletTooltip direction="top" offset={[0, -10]}>
                    Referencia B ({refPoint.lat.toFixed(4)}, {refPoint.lon.toFixed(4)})
                  </LeafletTooltip>
                </Marker>
                {effectivePointA && (
                  <Polyline
                    positions={[
                      [effectivePointA.lat, effectivePointA.lon],
                      [refPoint.lat, refPoint.lon],
                    ]}
                    pathOptions={{ color: '#38bdf8', weight: 1.8, dashArray: '5 5' }}
                  />
                )}
              </>
            )}

            {transectStart && transectEnd && (
              <Polyline
                positions={[
                  [transectStart.lat, transectStart.lon],
                  [transectEnd.lat, transectEnd.lon],
                ]}
                pathOptions={{ color: '#f59e0b', weight: 2.5, dashArray: '6 4' }}
              />
            )}

            <MapInteractionBridge
              grid={grid}
              clickMode={clickMode}
              onSelectPointA={onSelectPointA}
              onSelectPointB={onSelectPointB}
              onAddCustomTransectPoint={onAddCustomTransectPoint}
              onHover={setHover}
            />
          </MapContainer>
        )}
      </div>

      {/* Telemetría instantánea del cursor sobre la malla (~80 m) */}
      <div className="obs-hover-readout mono">
        {hover ? (
          <>
            <span>
              Coord: {hover.lat.toFixed(4)}, {hover.lon.toFixed(4)}
            </span>
            <span>
              Valor:{' '}
              <strong style={{ color: '#fafafa' }}>
                {directionGlyph(hover.value)} {formatSigned(hover.value, 1, unitLabel)}
              </strong>
            </span>
            <span>
              Elevación DEM:{' '}
              <strong>
                {hover.height_m !== null ? `${hover.height_m.toFixed(0)} m` : 'N/D'}
              </strong>
            </span>
            <span>
              Coherencia:{' '}
              <strong>
                {hover.coherence !== null ? hover.coherence.toFixed(2) : 'N/D'}
              </strong>
            </span>
          </>
        ) : (
          <span style={{ color: 'var(--text-muted)', fontFamily: 'var(--font-sans)' }}>
            Mueve el cursor sobre el mapa para leer cada píxel (~80 m) o haz clic para graficar su
            serie temporal.
          </span>
        )}
      </div>

      {/* Escala científica RdBu_r */}
      <div className="obs-colorbar">
        <div className="obs-colorbar__bar" />
        <div className="obs-colorbar__ticks mono">
          <span>−{vmax.toFixed(0)} {unitLabel}</span>
          <span>−{(vmax / 2).toFixed(0)}</span>
          <span>0</span>
          <span>+{(vmax / 2).toFixed(0)}</span>
          <span>+{vmax.toFixed(0)} {unitLabel}</span>
        </div>
        <div className="obs-colorbar__labels">
          <span>▼ Alejamiento del satélite (subsidencia LOS)</span>
          <span>▲ Acercamiento al satélite (inflación LOS)</span>
        </div>
      </div>

      {/* Sliders Fase 1 + Fase 2 (Opacidad, Umbral estable, Coherencia mínima) */}
      <div className="obs-slider-grid">
        <div className="obs-slider-item">
          <label htmlFor="slider-opacity">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
              <SlidersHorizontal size={12} /> Opacidad capa
            </span>
            <span className="mono">{Math.round(opacity * 100)}%</span>
          </label>
          <input
            id="slider-opacity"
            type="range"
            min={0.15}
            max={1}
            step={0.05}
            value={opacity}
            onChange={(e) => setOpacity(Number(e.target.value))}
          />
        </div>

        <div className="obs-slider-item">
          <label htmlFor="slider-stable">
            <span>Ocultar ruido |x| &lt;</span>
            <span className="mono">
              {stableThreshold} {unitLabel}
            </span>
          </label>
          <input
            id="slider-stable"
            type="range"
            min={0}
            max={thresholdMax}
            step={1}
            value={stableThreshold}
            onChange={(e) => setStableThreshold(Number(e.target.value))}
          />
        </div>

        <div className="obs-slider-item">
          <label htmlFor="slider-coh">
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 5 }}>
              <ShieldCheck size={12} color="#10b981" /> Coherencia mín. (Fase 2)
            </span>
            <span className="mono">
              {grid?.coherence_available
                ? `${minCoherence.toFixed(2)} (${grid.valid_pixel_pct}%)`
                : 'N/D'}
            </span>
          </label>
          <input
            id="slider-coh"
            type="range"
            min={0}
            max={0.85}
            step={0.05}
            disabled={!grid?.coherence_available}
            value={minCoherence}
            onChange={(e) => onChangeMinCoherence(Number(e.target.value))}
          />
          {grid?.coherence_available && (
            <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginTop: 2 }}>
              {[0, 0.3, 0.5, 0.7].map((c) => (
                <button
                  key={c}
                  type="button"
                  className={`obs-pill ${Math.abs(minCoherence - c) < 0.01 ? 'obs-pill--active' : ''}`}
                  style={{ padding: '2px 7px', fontSize: '0.7rem' }}
                  onClick={() => onChangeMinCoherence(c)}
                >
                  {c === 0 ? 'Todo' : `≥ ${c.toFixed(1)}`}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
    </section>
  );
};
