import React from 'react';
import type { TrendStatus } from '../../services/api';
import { STATUS_LABELS } from './colormap';

interface StatusBadgeProps {
  status: TrendStatus;
}

export const StatusBadge: React.FC<StatusBadgeProps> = ({ status }) => {
  const cfg = STATUS_LABELS[status] ?? STATUS_LABELS.estable;
  return (
    <span
      className={`obs-status-badge obs-status-badge--${status}`}
      title={cfg.title}
    >
      <span aria-hidden="true">{cfg.glyph}</span>
      <span>{cfg.label}</span>
    </span>
  );
};
