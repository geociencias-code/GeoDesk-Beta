import React from 'react';

interface KpiCardProps {
  label: string;
  value: string;
  sub?: string;
  toneColor?: string;
  icon?: React.ReactNode;
}

export const KpiCard: React.FC<KpiCardProps> = ({
  label,
  value,
  sub,
  toneColor,
  icon,
}) => {
  return (
    <div className="obs-kpi">
      <div className="obs-kpi__label">
        <span>{label}</span>
        {icon && <span aria-hidden="true">{icon}</span>}
      </div>
      <div className="obs-kpi__value" style={toneColor ? { color: toneColor } : undefined}>
        {value}
      </div>
      {sub && <div className="obs-kpi__sub">{sub}</div>}
    </div>
  );
};
