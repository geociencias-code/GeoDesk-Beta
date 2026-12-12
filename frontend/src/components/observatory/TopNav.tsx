import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, ExternalLink, Menu, X } from 'lucide-react';

const MONITOREO_SV_ORIGIN = 'https://geociencias.ues.edu.sv';

export const TopNav: React.FC = () => {
  const [seismicOpen, setSeismicOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const dropdownRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setSeismicOpen(false);
        setMobileOpen(false);
      }
    };
    const onClickOutside = (e: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target as Node)) {
        setSeismicOpen(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    document.addEventListener('mousedown', onClickOutside);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      document.removeEventListener('mousedown', onClickOutside);
    };
  }, []);

  return (
    <header className="obs-topnav-wrap">
      <nav aria-label="Navegación principal Monitoreo SV" className="obs-nav-glass">
        <a
          href={`${MONITOREO_SV_ORIGIN}/es/`}
          className="obs-brand"
          title="Volver a la portada principal de Monitoreo SV"
        >
          <svg
            width="26"
            height="26"
            viewBox="0 0 32 32"
            fill="none"
            aria-hidden="true"
          >
            <rect width="32" height="32" rx="8" fill="#18181b" stroke="rgba(255,255,255,0.12)" />
            <path
              d="M5 23L13 11L16 15L19 11L27 23Z"
              stroke="#ef4444"
              strokeWidth="2.1"
              strokeLinejoin="round"
            />
            <circle cx="16" cy="7.5" r="2.1" fill="#ff3b3b" />
          </svg>
          <span className="obs-brand__title">
            Monitoreo <span>SV</span>
          </span>
        </a>

        <div className="obs-nav-links">
          <div className="obs-dropdown" ref={dropdownRef}>
            <button
              type="button"
              className="obs-nav-link"
              aria-expanded={seismicOpen}
              aria-haspopup="menu"
              onClick={() => setSeismicOpen((v) => !v)}
            >
              <span>Monitoreo Sísmico</span>
              <ChevronDown
                size={15}
                style={{
                  transform: seismicOpen ? 'rotate(180deg)' : undefined,
                  transition: 'transform 0.18s ease',
                  color: '#a1a1aa',
                }}
              />
            </button>
            {seismicOpen && (
              <div className="obs-dropdown-menu" role="menu">
                <a
                  href={`${MONITOREO_SV_ORIGIN}/es/sismos/actividad`}
                  role="menuitem"
                >
                  <span>Señales en Vivo</span>
                  <ExternalLink size={13} color="#a1a1aa" />
                </a>
                <a
                  href={`${MONITOREO_SV_ORIGIN}/es/sismos/eventos`}
                  role="menuitem"
                >
                  <span>Catálogo Sísmico</span>
                  <ExternalLink size={13} color="#a1a1aa" />
                </a>
              </div>
            )}
          </div>

          <a href={`${MONITOREO_SV_ORIGIN}/es/monitor-gases/`} className="obs-nav-link">
            Red GEOSAL
          </a>

          <a href={`${MONITOREO_SV_ORIGIN}/es/das/`} className="obs-nav-link">
            DAS
          </a>

          <Link to="/" className="obs-nav-link obs-nav-link--active" aria-current="page">
            GeoDesk SV
          </Link>
        </div>

        <div className="obs-nav-right">
          <span className="obs-lang-pill" title="Serie InSAR operativa 2024–2026">
            <span className="obs-lang-pill__dot" aria-hidden="true" />
            <span>InSAR · ES</span>
          </span>

          <button
            type="button"
            className="obs-mobile-toggle"
            aria-label={mobileOpen ? 'Cerrar menú' : 'Abrir menú'}
            aria-expanded={mobileOpen}
            onClick={() => setMobileOpen((v) => !v)}
          >
            {mobileOpen ? <X size={18} /> : <Menu size={18} />}
          </button>
        </div>
      </nav>

      {mobileOpen && (
        <div className="obs-mobile-drawer">
          <a href={`${MONITOREO_SV_ORIGIN}/es/`} onClick={() => setMobileOpen(false)}>
            <span>Inicio Monitoreo SV</span>
            <ExternalLink size={14} />
          </a>
          <a href={`${MONITOREO_SV_ORIGIN}/es/sismos/actividad`} onClick={() => setMobileOpen(false)}>
            <span>Señales Sísmicas en Vivo</span>
            <ExternalLink size={14} />
          </a>
          <a href={`${MONITOREO_SV_ORIGIN}/es/sismos/eventos`} onClick={() => setMobileOpen(false)}>
            <span>Catálogo Sísmico</span>
            <ExternalLink size={14} />
          </a>
          <a href={`${MONITOREO_SV_ORIGIN}/es/monitor-gases/`} onClick={() => setMobileOpen(false)}>
            <span>Red GEOSAL</span>
            <ExternalLink size={14} />
          </a>
          <a href={`${MONITOREO_SV_ORIGIN}/es/das/`} onClick={() => setMobileOpen(false)}>
            <span>DAS (Fibra Óptica)</span>
            <ExternalLink size={14} />
          </a>
          <Link to="/" onClick={() => setMobileOpen(false)} style={{ color: '#ef4444', fontWeight: 700 }}>
            <span>GeoDesk SV (Observatorio InSAR)</span>
          </Link>
        </div>
      )}
    </header>
  );
};
