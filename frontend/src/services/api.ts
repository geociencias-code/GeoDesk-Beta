import axios from 'axios';

export const API_URL = (import.meta.env.VITE_API_URL ?? '').replace(/\/+$/, '');

export const api = axios.create({
  baseURL: API_URL,
  headers: {
    'Content-Type': 'application/json',
  },
  timeout: 45000,
});

export type ProjectionMode = 'los' | 'vertical';
export type GridMetric = 'velocity' | 'cumulative';
export type SeriesPreset = 'crater' | 'p95' | 'p05' | 'mean' | 'pixel';
export type TransectOrientation = 'we' | 'ns' | 'custom';
export type TrendStatus = 'estable' | 'tendencia_sostenida' | 'aceleracion_reciente';

export interface SparkPoint {
  date: string;
  value: number;
}

export interface VolcanoOverviewItem {
  id: string;
  name: string;
  short_name: string;
  lat: number;
  lon: number;
  bbox: [number, number, number, number];
  track: number;
  frame: number;
  summit_elevation_m: number;
  region: string;
  volcano_type: string;
  default_ref_lat: number;
  default_ref_lon: number;
  has_data: boolean;
  years_available: number[];
  n_epochs: number;
  grid_shape?: [number, number];
  valid_pixels?: number;
  total_pixels?: number;
  first_date?: string | null;
  last_date?: string | null;
  crater_velocity_mm_yr?: number | null;
  crater_velocity_std_mm_yr?: number | null;
  crater_cumulative_mm?: number | null;
  recent_velocity_mm_yr?: number | null;
  delta_rate_mm_yr?: number | null;
  annual_amplitude_mm?: number | null;
  residual_rmse_mm?: number | null;
  p05_velocity_mm_yr?: number | null;
  p95_velocity_mm_yr?: number | null;
  cum_p05_mm?: number | null;
  cum_p95_mm?: number | null;
  status: TrendStatus;
  coherence_available?: boolean;
  coherence_source?: string;
  height_available?: boolean;
  sparkline?: SparkPoint[];
}

export interface OverviewResponse {
  ok: boolean;
  projection: ProjectionMode;
  min_coherence: number;
  summary: {
    volcanoes_active: number;
    total_volcanoes: number;
    max_epochs: number;
    latest_date: string | null;
    total_measurements: number;
    track: number;
    frame: number;
    orbit_direction: string;
  };
  volcanoes: VolcanoOverviewItem[];
}

export interface VolcanoGridResponse {
  ok: boolean;
  volcano: string;
  meta: VolcanoOverviewItem;
  metric: GridMetric;
  unit: string;
  period: string;
  projection: ProjectionMode;
  min_coherence: number;
  date_start: string;
  date_end: string;
  n_epochs: number;
  rows: number;
  cols: number;
  bounds: [[number, number], [number, number]];
  lats_desc: number[];
  lons: number[];
  values: (number | null)[];
  height_m: (number | null)[] | null;
  coherence: (number | null)[] | null;
  coherence_available: boolean;
  coherence_source: string;
  height_available: boolean;
  incidence_available: boolean;
  valid_pixels: number;
  total_data_pixels: number;
  valid_pixel_pct: number;
  stats: {
    min: number | null;
    p05: number | null;
    median: number | null;
    p95: number | null;
    max: number | null;
    vmax_suggested: number;
  };
}

export interface SeriesPoint {
  date: string;
  t_yr: number;
  value: number | null;
  p25: number | null;
  p75: number | null;
  trend: number | null;
  seasonal: number | null;
  model: number | null;
  residual: number | null;
  is_anomaly: boolean;
}

export interface TimelineEvent {
  type: 'year_boundary' | 'constellation_transition';
  date?: string;
  start?: string;
  end?: string;
  label: string;
  description?: string;
}

export interface VolcanoTimeseriesResponse {
  ok: boolean;
  volcano: string;
  meta: VolcanoOverviewItem;
  mode: SeriesPreset;
  label: string;
  period: string;
  projection: ProjectionMode;
  min_coherence: number;
  differential: boolean;
  selection: {
    lat: number;
    lon: number;
    radius_m: number;
    n_pixels: number;
    height_m: number | null;
    coherence: number | null;
    incidence_deg: number | null;
  };
  reference: {
    lat: number;
    lon: number;
    radius_m: number;
    n_pixels: number;
    height_m: number | null;
    coherence: number | null;
  } | null;
  stats: {
    velocity_mm_yr: number | null;
    velocity_std_mm_yr: number | null;
    cumulative_mm: number | null;
    r2: number | null;
    has_seasonal_fit: boolean;
    annual_amplitude_mm: number | null;
    semiannual_amplitude_mm: number | null;
    residual_rmse_mm: number | null;
    residual_sigma_mm: number | null;
    n_anomalies: number;
    n_epochs: number;
    date_start: string;
    date_end: string;
    status: TrendStatus;
    vel_full_mm_yr: number | null;
    vel_historical_mm_yr: number | null;
    vel_recent_mm_yr: number | null;
    delta_rate_mm_yr: number | null;
  };
  events: TimelineEvent[];
  series: SeriesPoint[];
}

export interface TransectSample {
  distance_km: number;
  lat: number;
  lon: number;
  velocity_mm_yr: number | null;
  cumulative_mm: number | null;
  height_m: number | null;
  coherence: number | null;
}

export interface VolcanoTransectResponse {
  ok: boolean;
  volcano: string;
  orientation: TransectOrientation;
  signed_from_center: boolean;
  period: string;
  projection: ProjectionMode;
  min_coherence: number;
  date_start: string;
  date_end: string;
  total_length_km: number;
  start: { lat: number; lon: number };
  end: { lat: number; lon: number };
  elevation_velocity_corr: number | null;
  has_elevation: boolean;
  samples: TransectSample[];
}

export interface CompareRow {
  id: string;
  name: string;
  short_name: string;
  summit_elevation_m: number;
  velocity_mm_yr: number | null;
  velocity_std_mm_yr: number | null;
  cumulative_mm: number | null;
  vel_historical_mm_yr: number | null;
  vel_recent_mm_yr: number | null;
  delta_rate_mm_yr: number | null;
  annual_amplitude_mm: number | null;
  residual_rmse_mm: number | null;
  r2: number | null;
  status: TrendStatus;
  n_epochs: number;
  last_date: string;
}

export interface CompareResponse {
  ok: boolean;
  mode: SeriesPreset;
  projection: ProjectionMode;
  min_coherence: number;
  volcanoes: string[];
  rows: CompareRow[];
  timeline: Array<Record<string, string | number | null>>;
  events: TimelineEvent[];
}

export async function fetchOverview(
  projection: ProjectionMode = 'los',
  minCoherence = 0,
): Promise<OverviewResponse> {
  const { data } = await api.get<OverviewResponse>('/api/viz/overview', {
    params: { projection, min_coherence: minCoherence },
  });
  return data;
}

export async function fetchVolcanoGrid(
  volcano: string,
  params: {
    metric?: GridMetric;
    period?: string;
    projection?: ProjectionMode;
    min_coherence?: number;
  } = {},
): Promise<VolcanoGridResponse> {
  const { data } = await api.get<VolcanoGridResponse>(`/api/viz/volcanoes/${volcano}/grid`, {
    params,
  });
  return data;
}

export async function fetchVolcanoTimeseries(
  volcano: string,
  params: {
    mode?: SeriesPreset;
    lat?: number;
    lon?: number;
    radius_m?: number;
    ref_lat?: number;
    ref_lon?: number;
    ref_radius_m?: number;
    period?: string;
    projection?: ProjectionMode;
    min_coherence?: number;
  } = {},
): Promise<VolcanoTimeseriesResponse> {
  const { data } = await api.get<VolcanoTimeseriesResponse>(
    `/api/viz/volcanoes/${volcano}/timeseries`,
    { params },
  );
  return data;
}

export async function fetchVolcanoTransect(
  volcano: string,
  params: {
    orientation?: TransectOrientation;
    start_lat?: number;
    start_lon?: number;
    end_lat?: number;
    end_lon?: number;
    period?: string;
    projection?: ProjectionMode;
    min_coherence?: number;
  } = {},
): Promise<VolcanoTransectResponse> {
  const { data } = await api.get<VolcanoTransectResponse>(
    `/api/viz/volcanoes/${volcano}/transect`,
    { params },
  );
  return data;
}

export async function fetchComparison(params: {
  volcanoes?: string[];
  mode?: SeriesPreset;
  projection?: ProjectionMode;
  min_coherence?: number;
} = {}): Promise<CompareResponse> {
  const { data } = await api.get<CompareResponse>('/api/viz/compare', {
    params: {
      volcanoes: params.volcanoes?.join(','),
      mode: params.mode ?? 'crater',
      projection: params.projection ?? 'los',
      min_coherence: params.min_coherence ?? 0,
    },
  });
  return data;
}

export function buildExportUrl(
  volcano: string,
  params: {
    format: 'csv' | 'geojson';
    mode?: SeriesPreset;
    lat?: number;
    lon?: number;
    radius_m?: number;
    ref_lat?: number;
    ref_lon?: number;
    ref_radius_m?: number;
    period?: string;
    projection?: ProjectionMode;
    min_coherence?: number;
  },
): string {
  const sp = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null) {
      sp.set(k, String(v));
    }
  });
  return `${API_URL}/api/viz/volcanoes/${encodeURIComponent(volcano)}/export?${sp.toString()}`;
}

export default api;
