// BranchMap — a shop's branches on a map (the storefront's "View on map"). One dot per branch (a styled, empty
// Leaflet div icon — no HTML is ever handed to Leaflet): the focused one large and pulsing, the one being
// shopped ringed in the accent. Seller text (branch names) reaches Leaflet only as
// elements whose text was set with textContent (popupContent.ts) — never as HTML.
import React, { useEffect, useRef } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import { textElement } from './popupContent';

export interface MapBranch {
  id: string;
  name: string;
  lat: number;
  lng: number;
}

interface BranchMapProps {
  branches: MapBranch[];
  focusId: string;
  currentId: string | null;
  /** A dot was pressed: focus that branch. */
  onFocus?: (id: string) => void;
  className?: string;
}

const BranchMap: React.FC<BranchMapProps> = ({ branches, focusId, currentId, onFocus, className = '' }) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<L.Map | null>(null);
  const layerRef = useRef<L.LayerGroup | null>(null);
  const onFocusRef = useRef(onFocus);
  useEffect(() => { onFocusRef.current = onFocus; }, [onFocus]);

  // The map itself: created once, removed on unmount.
  useEffect(() => {
    if (!containerRef.current || mapRef.current) return undefined;
    const map = L.map(containerRef.current, { zoomControl: true, scrollWheelZoom: true, attributionControl: true });
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '© OpenStreetMap contributors',
    }).addTo(map);
    layerRef.current = L.layerGroup().addTo(map);
    mapRef.current = map;
    return () => {
      map.remove();
      mapRef.current = null;
      layerRef.current = null;
    };
  }, []);

  // The dots, and the view: redrawn when the branches or the focus change.
  useEffect(() => {
    const map = mapRef.current;
    const layer = layerRef.current;
    if (!map || !layer) return;
    layer.clearLayers();
    const points = branches.filter((b) => Number.isFinite(b.lat) && Number.isFinite(b.lng));
    points.forEach((b) => {
      const focused = b.id === focusId;
      const size = focused ? 26 : 18;
      const icon = L.divIcon({
        className: `branch-dot${focused ? ' branch-dot--focus' : ''}${b.id === currentId ? ' branch-dot--current' : ''}`,
        iconSize: [size, size],
      });
      // `title` / `alt` are set by Leaflet as properties (text), never parsed.
      const marker = L.marker([b.lat, b.lng], { icon, title: b.name, alt: b.name, keyboard: true, riseOnHover: true });
      marker.bindTooltip(textElement('span', b.name, 'branch-map__label'), {
        direction: 'top', offset: [0, -size / 2], permanent: focused, className: 'branch-map__tooltip',
      });
      marker.on('click', () => onFocusRef.current?.(b.id));
      marker.addTo(layer);
    });
    const focus = points.find((b) => b.id === focusId);
    if (focus) {
      map.setView([focus.lat, focus.lng], points.length > 1 ? Math.max(map.getZoom() || 0, 15) : 16, { animate: false });
    } else if (points.length) {
      map.fitBounds(L.latLngBounds(points.map((b) => [b.lat, b.lng] as [number, number])), { padding: [40, 40] });
    }
  }, [branches, focusId, currentId]);

  return <div ref={containerRef} className={`branch-map ${className}`.trim()} data-testid="branch-map" />;
};

export default BranchMap;
