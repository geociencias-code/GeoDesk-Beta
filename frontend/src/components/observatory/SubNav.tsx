import React from 'react';
import { NavLink, useParams } from 'react-router-dom';
import { Activity, BookOpen, GitCompare } from 'lucide-react';

const VOLCANO_PILLS = [
  { id: 'santa_ana', label: 'Santa Ana' },
  { id: 'san_salvador', label: 'San Salvador' },
  { id: 'san_vicente', label: 'San Vicente' },
  { id: 'san_miguel', label: 'San Miguel' },
  { id: 'ilopango', label: 'Ilopango' },
];

export const SubNav: React.FC = () => {
  const { volcanoId } = useParams<{ volcanoId?: string }>();

  return (
    <div className="obs-subnav-wrap">
      <div className="obs-container">
        <nav aria-label="Navegación interna de GeoDesk SV" className="obs-subnav">
          <div className="obs-tabs">
            <NavLink
              to="/"
              end
              className={({ isActive }) => `obs-tab ${isActive ? 'obs-tab--active' : ''}`}
            >
              <Activity size={15} />
              <span>Observatorio Nacional</span>
            </NavLink>

            <NavLink
              to="/comparar"
              className={({ isActive }) => `obs-tab ${isActive ? 'obs-tab--active' : ''}`}
            >
              <GitCompare size={15} />
              <span>Comparativa Multi-Volcán</span>
            </NavLink>

            <NavLink
              to="/metodologia"
              className={({ isActive }) => `obs-tab ${isActive ? 'obs-tab--active' : ''}`}
            >
              <BookOpen size={15} />
              <span>Metodología InSAR</span>
            </NavLink>
          </div>

          <div className="obs-volcano-pills" aria-label="Acceso rápido por volcán">
            {VOLCANO_PILLS.map((v) => {
              const active = volcanoId === v.id;
              return (
                <NavLink
                  key={v.id}
                  to={`/volcan/${v.id}`}
                  aria-current={active ? 'page' : undefined}
                  className={`obs-volcano-pill ${active ? 'obs-volcano-pill--active' : ''}`}
                >
                  {v.label}
                </NavLink>
              );
            })}
          </div>
        </nav>
      </div>
    </div>
  );
};
