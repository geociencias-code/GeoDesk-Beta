import React from 'react';
import { Outlet } from 'react-router-dom';
import { TopNav } from './TopNav';
import { SubNav } from './SubNav';
import { Footer } from './Footer';

export const ObservatoryLayout: React.FC = () => {
  return (
    <div className="obs-shell">
      <TopNav />
      <main className="obs-main">
        <SubNav />
        <div className="obs-container">
          <Outlet />
        </div>
      </main>
      <Footer />
    </div>
  );
};
