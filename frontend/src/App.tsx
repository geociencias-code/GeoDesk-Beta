import React from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { ObservatoryLayout } from './components/observatory/ObservatoryLayout';
import { OverviewPage } from './pages/Observatory/OverviewPage';
import { VolcanoDetailPage } from './pages/Observatory/VolcanoDetailPage';
import { ComparePage } from './pages/Observatory/ComparePage';
import { MethodologyPage } from './pages/Observatory/MethodologyPage';

const ROUTER_BASENAME = (import.meta.env.BASE_URL || '/').replace(/\/+$/, '') || '/';

const App: React.FC = () => {
  return (
    <BrowserRouter basename={ROUTER_BASENAME}>
      <Routes>
        <Route element={<ObservatoryLayout />}>
          <Route index element={<OverviewPage />} />
          <Route path="volcan/:volcanoId" element={<VolcanoDetailPage />} />
          <Route path="comparar" element={<ComparePage />} />
          <Route path="metodologia" element={<MethodologyPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  );
};

export default App;
