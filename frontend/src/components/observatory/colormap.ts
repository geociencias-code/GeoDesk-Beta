import type { TrendStatus } from '../../services/api';

const RDBU_R_STOPS: Array<[number, number, number]> = [
  [5, 48, 97],     // -1.00 Azul profundo (alejamiento / subsidencia máx)
  [33, 102, 172],  // -0.75
  [67, 147, 195],  // -0.50
  [146, 197, 222], // -0.25
  [245, 245, 245], //  0.00 Estable
  [244, 165, 130], // +0.25
  [214, 96, 77],   // +0.50
  [178, 24, 43],   // +0.75
  [103, 0, 31],    // +1.00 Carmesí intenso (acercamiento / inflación máx)
];

function buildLut(): Uint8ClampedArray {
  const lut = new Uint8ClampedArray(256 * 3);
  const segs = RDBU_R_STOPS.length - 1;
  for (let i = 0; i < 256; i++) {
    const t = (i / 255) * segs;
    const idx = Math.min(segs - 1, Math.floor(t));
    const frac = t - idx;
    const c0 = RDBU_R_STOPS[idx];
    const c1 = RDBU_R_STOPS[idx + 1];
    lut[i * 3] = Math.round(c0[0] + (c1[0] - c0[0]) * frac);
    lut[i * 3 + 1] = Math.round(c0[1] + (c1[1] - c0[1]) * frac);
    lut[i * 3 + 2] = Math.round(c0[2] + (c1[2] - c0[2]) * frac);
  }
  return lut;
}

const LUT = buildLut();

export function valueToRgb(value: number, vmax: number): [number, number, number] {
  const safeMax = Math.max(1e-3, vmax);
  const norm = Math.max(-1, Math.min(1, value / safeMax));
  const idx = Math.max(0, Math.min(255, Math.round(((norm + 1) / 2) * 255)));
  return [LUT[idx * 3], LUT[idx * 3 + 1], LUT[idx * 3 + 2]];
}

export function formatSigned(
  val: number | null | undefined,
  decimals = 1,
  unit = '',
): string {
  if (val === null || val === undefined || !Number.isFinite(val)) {
    return '—';
  }
  const fixed = val.toFixed(decimals);
  const sign = val > 0 ? '+' : val < 0 ? '−' : '';
  const absFixed = Math.abs(val).toFixed(decimals);
  const suffix = unit ? ` ${unit}` : '';
  return val === 0 ? `${fixed}${suffix}` : `${sign}${absFixed}${suffix}`;
}

export function directionGlyph(val: number | null | undefined, deadband = 1.5): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '●';
  if (val >= deadband) return '▲';
  if (val <= -deadband) return '▼';
  return '●';
}

export function valueToneColor(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return 'var(--text-muted)';
  if (val >= 2) return '#fb7185';
  if (val <= -2) return '#38bdf8';
  return '#d4d4d8';
}

export const STATUS_LABELS: Record<TrendStatus, { label: string; glyph: string; title: string }> = {
  estable: {
    label: 'Estable',
    glyph: '●',
    title: 'Velocidad media < 5 mm/año sin cambio reciente significativo en la tasa.',
  },
  tendencia_sostenida: {
    label: 'Tendencia sostenida',
    glyph: '▲',
    title: 'Deformación acumulada sostenida (|v| ≥ 5 mm/año) sin quiebre abrupto reciente.',
  },
  aceleracion_reciente: {
    label: 'Cambio de tasa reciente',
    glyph: '◆',
    title: 'Diferencia ≥ 10 mm/año entre la tasa reciente y la tasa histórica previa.',
  },
};

export const VOLCANO_COLORS: Record<string, string> = {
  santa_ana: '#ef4444',
  san_salvador: '#38bdf8',
  san_miguel: '#f59e0b',
  san_vicente: '#a78bfa',
  ilopango: '#10b981',
};
