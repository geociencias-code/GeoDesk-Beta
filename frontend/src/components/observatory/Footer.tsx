import React from 'react';
import { Link } from 'react-router-dom';
import { ExternalLink } from 'lucide-react';

export const Footer: React.FC = () => {
  return (
    <footer className="obs-footer">
      <div className="obs-container">
        <div className="obs-footer__inner">
          <div>
            <strong style={{ color: '#fafafa' }}>
              GeoDesk <span style={{ color: '#ef4444' }}>SV</span>
            </strong>{' '}
            · Instituto de Geociencias · Universidad de El Salvador (Monitoreo SV / Proyecto SATREPS).
            <div style={{ marginTop: 4, fontSize: '0.75rem', color: '#71717a' }}>
              Datos Sentinel-1 (ESA Copernicus / ASF HyP3 &amp; MintPy+ERA5). Información científica
              descriptiva; no sustituye avisos oficiales de Protección Civil.
            </div>
          </div>

          <div className="obs-footer__links">
            <Link to="/">Observatorio</Link>
            <Link to="/comparar">Comparativa</Link>
            <Link to="/metodologia">Metodología</Link>
            <a href="https://geociencias.ues.edu.sv/es/" style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
              <span>Monitoreo SV</span>
              <ExternalLink size={12} />
            </a>
          </div>
        </div>
      </div>
    </footer>
  );
};
