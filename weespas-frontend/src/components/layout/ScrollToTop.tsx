import { useEffect } from 'react';
import { useLocation } from 'react-router';

const ScrollToTop: React.FC = () => {
  const { pathname } = useLocation();

  // A new page starts at its top AT ONCE. The site scrolls smoothly (reset.css), and a smooth scroll that is still
  // running when the next page lays out stops part-way down it — so this one jump is explicitly instant.
  useEffect(() => {
    window.scrollTo({ top: 0, left: 0, behavior: 'instant' as ScrollBehavior });
  }, [pathname]);

  return null;
};

export default ScrollToTop;
