import React from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, Compass, Cpu, Database, Layers, Mountain, ShieldAlert } from 'lucide-react';

export const MethodologyPage: React.FC = () => {
  return (
    <div>
      <header className="obs-detail-header">
        <div>
          <h1 className="obs-detail-header__title">Metodología Científica InSAR</h1>
          <p className="obs-detail-header__sub">
            Transparencia completa sobre adquisición satelital, inversión de red SBAS, modelado
            estacional y límites de interpretación física.
          </p>
        </div>

        <Link to="/volcan/santa_ana" className="obs-btn obs-btn--primary obs-btn--sm">
          <span>Ir al Observatorio</span>
          <ArrowRight size={14} />
        </Link>
      </header>

      <div className="obs-method-grid">
        <article className="obs-card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
            <Compass size={17} color="#ef4444" />
            <h2 style={{ fontSize: '1.02rem', fontWeight: 700 }}>
              1. Geometría Sentinel-1 (LOS Descendente)
            </h2>
          </div>
          <p style={{ fontSize: '0.86rem', color: 'var(--text-secondary)' }}>
            Los datos provienen de la misión Copernicus Sentinel-1 (Banda C, longitud de onda λ ≈
            5.55 cm) sobre <strong>Track 128 · Frame 547</strong> en órbita descendente (~06:00 hora
            local, satélite viajando N→S y mirando al Oeste con ángulo de incidencia medio ~39°).
          </p>
          <ul
            style={{
              marginTop: 10,
              paddingLeft: 18,
              fontSize: '0.83rem',
              color: 'var(--text-muted)',
              display: 'grid',
              gap: 6,
            }}
          >
            <li>
              <strong style={{ color: '#fb7185' }}>Valores positivos (+ / ▲):</strong> movimiento del
              terreno <em>hacia</em> el satélite (acortamiento de rango LOS; típico de levantamiento
              / inflación o movimiento hacia el Este).
            </li>
            <li>
              <strong style={{ color: '#38bdf8' }}>Valores negativos (− / ▼):</strong> movimiento
              del terreno <em>alejándose</em> del satélite (subsidencia, compactación o movimiento
              hacia el Oeste).
            </li>
          </ul>
        </article>

        <article className="obs-card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
            <Cpu size={17} color="#ef4444" />
            <h2 style={{ fontSize: '1.02rem', fontWeight: 700 }}>
              2. Cadena Interferométrica y ERA5
            </h2>
          </div>
          <p style={{ fontSize: '0.86rem', color: 'var(--text-secondary)' }}>
            Cada par de adquisiciones consecutivas (12 días o puente multi-plataforma S1A/S1C/S1D) se
            procesa en interferogramas desenrollados mediante ASF HyP3 (GAMMA) o nuestro trabajador
            local ISCE2 cuando se agota la cuota mensual.
          </p>
          <p style={{ fontSize: '0.84rem', color: 'var(--text-muted)', marginTop: 8 }}>
            Posteriormente, <strong>MintPy</strong> ejecuta inversión de red SBAS ponderada por
            coherencia, corrección de errores de cierre (<em>phase closure</em>), rampa orbital
            lineal, residuo topográfico DEM y mitigación troposférica con reanálisis{' '}
            <strong>ERA5 (ECMWF)</strong> vía PyAPS.
          </p>
        </article>

        <article className="obs-card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
            <Layers size={17} color="#ef4444" />
            <h2 style={{ fontSize: '1.02rem', fontWeight: 700 }}>
              3. Empalme Multi-Anual Píxel a Píxel
            </h2>
          </div>
          <p style={{ fontSize: '0.86rem', color: 'var(--text-secondary)' }}>
            Para sostener una memoria y resolución consistentes (~80 m por píxel en mallas de
            ~140×150 celdas), cada pila anual (2024, 2025, 2026) se empalma{' '}
            <strong>coordenada por coordenada</strong>:
          </p>
          <div className="obs-equation">
            D_total(t, r, c) = D_año(t, r, c) − D_año(t₀, r, c) + D_prev(t_fin, r, c)
          </div>
          <p style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>
            Además, el <strong>Modo Diferencial (A − B)</strong> permite fijar un punto de
            referencia estable B en la base del volcán para restar rampas residuales o retrasos
            atmosféricos comunes a toda la escena.
          </p>
        </article>

        <article className="obs-card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
            <Database size={17} color="#ef4444" />
            <h2 style={{ fontSize: '1.02rem', fontWeight: 700 }}>
              4. Descomposición Estacional y Anomalías
            </h2>
          </div>
          <p style={{ fontSize: '0.86rem', color: 'var(--text-secondary)' }}>
            El clima tropical de El Salvador (estación seca/lluviosa) induce oscilaciones anuales de
            humedad de suelo y vapor de agua residual. Ajustamos conjuntamente tendencia secular y
            armónicos anuales/semestrales:
          </p>
          <div className="obs-equation">
            d(t) = v·t + a₁cos(2πt) + b₁sin(2πt) + a₂cos(4πt) + b₂sin(4πt) + c
          </div>
          <p style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>
            Las épocas cuyos residuos superan <strong>±2σ</strong> quedan marcadas para detectar
            posibles saltos episódicos o anomalías no estacionales. En 2026 se señala la transición
            de constelación <em>Sentinel-1A → Sentinel-1D</em> (mayo–agosto 2026).
          </p>
        </article>

        <article className="obs-card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
            <Mountain size={17} color="#a78bfa" />
            <h2 style={{ fontSize: '1.02rem', fontWeight: 700 }}>
              5. Capas Fase 2: DEM, Coherencia y Vertical Aprox.
            </h2>
          </div>
          <ul
            style={{
              paddingLeft: 18,
              fontSize: '0.84rem',
              color: 'var(--text-secondary)',
              display: 'grid',
              gap: 8,
            }}
          >
            <li>
              <strong>Elevación DEM en transectas:</strong> superpone el perfil topográfico al perfil
              de velocidad y calcula la correlación de Pearson <em>r(Elevación, Velocidad)</em>.
            </li>
            <li>
              <strong>Máscara de coherencia:</strong> filtra zonas vegetadas densas o cráteres con
              decorrelación temporal para elevar la confiabilidad de la serie.
            </li>
            <li>
              <strong>Proyección Vertical Aproximada:</strong> calcula{' '}
              <code>d_vert ≈ d_LOS / cos(θ)</code> usando el ángulo de incidencia real por píxel.
              Esta aproximación asume deformación horizontal nula; en flancos con desplazamiento lateral
              solo es rigurosa mediante combinación Ascendente + Descendente.
            </li>
          </ul>
        </article>

        <article className="obs-card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
            <ShieldAlert size={17} color="#ef4444" />
            <h2 style={{ fontSize: '1.02rem', fontWeight: 700 }}>
              6. Datos Abiertos e Interpretación
            </h2>
          </div>
          <p style={{ fontSize: '0.86rem', color: 'var(--text-secondary)' }}>
            Cada vista de volcán permite descargar directamente la serie temporal en{' '}
            <strong>CSV</strong> (con metadatos geodésicos) y la malla espacial completa en{' '}
            <strong>GeoJSON</strong> lista para abrir en QGIS o Python.
          </p>
          <p style={{ fontSize: '0.83rem', color: 'var(--text-muted)', marginTop: 10 }}>
            Este portal es un observatorio científico y académico de la Universidad de El Salvador.
            Las clasificaciones estadísticas de tasa no constituyen declaratorias ni niveles de alerta
            volcánica oficial.
          </p>
        </article>
      </div>
    </div>
  );
};
