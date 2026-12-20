// The "Floor plan" label on a listing card: nothing is asked until the visitor shows interest; with a pointer the plan
// appears while the label (or the pop-up) is pointed at and goes when the pointer leaves; on touch a tap opens it as a
// sheet. What is shown is what the server lets this visitor open — and "none" is said, not hidden.
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('../../api/propertyDocuments', async (orig) => ({
  ...(await orig<typeof import('../../api/propertyDocuments')>()),
  listPropertyDocuments: vi.fn(),
  fetchPropertyDocumentFile: vi.fn(),
}));
vi.mock('../../context/AuthContext', () => ({ useAuth: () => ({ token: 'tok' }) }));

import { fetchPropertyDocumentFile, listPropertyDocuments, type PropertyDocument } from '../../api/propertyDocuments';
import FloorPlanChip from './FloorPlanChip';
import PropertyCard from './PropertyCard';
import type { Property } from '../../types/propertyApi';

const list = vi.mocked(listPropertyDocuments);
const file = vi.mocked(fetchPropertyDocumentFile);
const doc = (over: Partial<PropertyDocument> = {}): PropertyDocument => ({
  id: 'd1', kind: 'floor_plan', title: 'Ground floor', mime_type: 'image/png', file_size: 1200, access: 'public', ...over,
});

let hover = true;
function renderChip(ui = <FloorPlanChip propertyId="p1" title="Flat in Kilimani" />) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  hover = true;
  const noop = () => undefined;
  window.matchMedia = ((q: string) => ({ matches: q.includes('hover') ? hover : false, media: q, addEventListener: noop, removeEventListener: noop })) as unknown as typeof window.matchMedia;
  URL.createObjectURL = vi.fn(() => 'blob:http://localhost/plan-1');
  URL.revokeObjectURL = vi.fn();
  list.mockResolvedValue([doc()]);
  file.mockResolvedValue(new Blob(['x'], { type: 'image/png' }));
});

describe('FloorPlanChip — with a pointer', () => {
  it('asks for nothing until the label is pointed at; then shows the plan; pointing away closes it', async () => {
    renderChip();
    const chip = screen.getByRole('button', { name: 'Floor plan' });
    expect(list).not.toHaveBeenCalled();
    expect(screen.queryByTestId('floor-plan-pop')).not.toBeInTheDocument();

    fireEvent.pointerEnter(chip);
    const pop = await screen.findByTestId('floor-plan-pop');
    expect(pop).toHaveAttribute('role', 'tooltip');
    expect(chip).toHaveAttribute('aria-expanded', 'true');
    const img = await screen.findByRole('img', { name: 'Floor plan — Ground floor' });
    expect(img).toHaveAttribute('src', 'blob:http://localhost/plan-1');
    expect(list).toHaveBeenCalledWith('p1', 'tok');
    expect(file).toHaveBeenCalledWith('p1', expect.objectContaining({ id: 'd1' }), 'tok');

    fireEvent.pointerLeave(chip);
    await waitFor(() => expect(screen.queryByTestId('floor-plan-pop')).not.toBeInTheDocument());
    expect(chip).toHaveAttribute('aria-expanded', 'false');
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:http://localhost/plan-1');
  });

  it('a pointer that only passes over the label opens nothing and asks for nothing', async () => {
    renderChip();
    const chip = screen.getByRole('button', { name: 'Floor plan' });
    fireEvent.pointerEnter(chip);
    fireEvent.pointerLeave(chip);
    await act(async () => { await new Promise((r) => setTimeout(r, 320)); });
    expect(screen.queryByTestId('floor-plan-pop')).not.toBeInTheDocument();
    expect(list).not.toHaveBeenCalled();
  });

  it('moving from the label into the pop-up keeps it open; Escape closes it', async () => {
    renderChip();
    const chip = screen.getByRole('button', { name: 'Floor plan' });
    fireEvent.pointerEnter(chip);
    const pop = await screen.findByTestId('floor-plan-pop');
    fireEvent.pointerLeave(chip);
    fireEvent.pointerEnter(pop);
    await act(async () => { await new Promise((r) => setTimeout(r, 220)); });
    expect(screen.getByTestId('floor-plan-pop')).toBeInTheDocument();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByTestId('floor-plan-pop')).not.toBeInTheDocument();
  });

  it('no floor plan for this visitor: said plainly; the second look asks the server no more', async () => {
    list.mockResolvedValue([doc({ kind: 'other' })]);
    renderChip();
    const chip = screen.getByRole('button', { name: 'Floor plan' });
    fireEvent.pointerEnter(chip);
    expect(await screen.findByTestId('floor-plan-none')).toHaveTextContent('No floor plan is shared for this listing yet.');
    expect(file).not.toHaveBeenCalled();
    fireEvent.pointerLeave(chip);
    await waitFor(() => expect(screen.queryByTestId('floor-plan-pop')).not.toBeInTheDocument());
    fireEvent.pointerEnter(chip);
    expect(await screen.findByTestId('floor-plan-none')).toBeInTheDocument();
    expect(list).toHaveBeenCalledTimes(1);
  });

  it('a PDF plan is offered as a file to open, not drawn', async () => {
    list.mockResolvedValue([doc({ mime_type: 'application/pdf', title: 'Plans' })]);
    file.mockResolvedValue(new Blob(['%PDF'], { type: 'application/pdf' }));
    renderChip();
    fireEvent.pointerEnter(screen.getByRole('button', { name: 'Floor plan' }));
    const offered = await screen.findByTestId('floor-plan-file');
    expect(offered).toHaveTextContent('Plans (PDF)');
    expect(screen.getByRole('link', { name: 'Open' })).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
  });

  it('a failure is said, and nothing is drawn', async () => {
    list.mockRejectedValue(new Error('boom'));
    renderChip();
    fireEvent.pointerEnter(screen.getByRole('button', { name: 'Floor plan' }));
    expect(await screen.findByTestId('floor-plan-error')).toBeInTheDocument();
  });
});

describe('FloorPlanChip — on touch', () => {
  beforeEach(() => { hover = false; });

  it('a tap opens the plan as a sheet (a dialog with a close button); a tap outside closes it', async () => {
    renderChip();
    const chip = screen.getByRole('button', { name: 'Floor plan' });
    expect(chip).toHaveAttribute('aria-haspopup', 'dialog');
    fireEvent.pointerEnter(chip, { pointerType: 'touch' });
    fireEvent.click(chip);
    const sheet = await screen.findByRole('dialog', { name: 'Floor plan of Flat in Kilimani' });
    expect(sheet).toHaveAttribute('aria-modal', 'true');
    expect(await screen.findByRole('img', { name: 'Floor plan — Ground floor' })).toBeInTheDocument();
    fireEvent.click(document.querySelector('.fplan-sheet__scrim') as Element);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    fireEvent.click(chip);
    fireEvent.click(await screen.findByRole('button', { name: 'Close the floor plan' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

describe('PropertyCard — the label never opens the listing', () => {
  it('every card carries the label; pressing it (or keys on it) does not select the card', async () => {
    hover = false;
    const onSelect = vi.fn();
    const property = { id: 'p9', title: 'Two-bed in Lavington', price: 50000, currency: 'KES', listing_type: 'rent' } as Property;
    renderChip(<PropertyCard property={property} onSelect={onSelect} />);
    const chip = screen.getByTestId('floor-plan-chip');
    fireEvent.click(chip);
    fireEvent.keyDown(chip, { key: 'Enter' });
    expect(await screen.findByRole('dialog', { name: 'Floor plan of Two-bed in Lavington' })).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('floor-plan-sheet'));
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /Two-bed in Lavington/ }));
    expect(onSelect).toHaveBeenCalledWith(property);
  });
});
