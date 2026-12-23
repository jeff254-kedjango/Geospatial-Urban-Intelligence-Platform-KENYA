import React, { ReactNode } from 'react';
import { useLocation } from 'react-router';
import './PageTransition.css';

/** The id of the route's <main> (the skip link's target). */
export const MAIN_CONTENT_ID = 'main-content';

interface PageTransitionProps {
  children: ReactNode;
}

const PageTransition: React.FC<PageTransitionProps> = ({ children }) => {
  const location = useLocation();

  return (
    // The route's content is the page's ONE <main> landmark (UX sweep F-14: 272 of 352 visits had none), and the
    // target of the "Skip to main content" link (components/layout/SkipLink.tsx): focusable by script, not by Tab.
    <main key={location.pathname} id={MAIN_CONTENT_ID} tabIndex={-1} className="page-transition">
      {children}
    </main>
  );
};

export default PageTransition;
