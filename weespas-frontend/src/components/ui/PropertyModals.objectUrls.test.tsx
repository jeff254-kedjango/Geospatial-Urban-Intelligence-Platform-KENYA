// M13-H19 — every object URL the property modals create for an upload preview is revoked: when the picture is
// removed, when the modal closes, and when the modal UNMOUNTS with previews still open (the case that leaked: the
// edit modal's unmount effect closed over the first render's empty list; the add modal had no unmount path at all).
// COMPONENT test (jsdom, stubbed fetch): it counts URL.createObjectURL / URL.revokeObjectURL calls.
import { useState } from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent } from '@testing-library/react';
import AddPropertyModal from './AddPropertyModal';
import EditPropertyModal from './EditPropertyModal';
import { renderWithAuth } from '../../test-utils/authHarness';
import { fakeToken, seedSession, stubApi, userWithRoles } from '../../test-utils/protectedPageHarness';

const AGENT = userWithRoles('agent');
const TOKEN = fakeToken('sess-owner');
const created: string[] = [];
const revoked: string[] = [];
const picture = (name: string) => new File(['SYNTHETIC'], name, { type: 'image/png' });
const PROPERTY = { id: 'p-1', title: 'Flat (TEST)', description: 'x', price: 1, images: [], videos: [] } as never;

beforeEach(() => {
  localStorage.clear();
  created.length = 0; revoked.length = 0;
  URL.createObjectURL = vi.fn(() => { const u = `blob:http://localhost/${created.length + 1}`; created.push(u); return u; });
  URL.revokeObjectURL = vi.fn((u: string) => { revoked.push(u); });
  seedSession(TOKEN, AGENT);
  stubApi({ 'GET /auth/me': () => ({ body: AGENT }) });
});
afterEach(() => { vi.unstubAllGlobals(); });

async function pick(container: HTMLElement, names: string[]) {
  const input = container.ownerDocument.querySelector('input[type="file"][multiple]') as HTMLInputElement;
  expect(input).not.toBeNull();
  await act(async () => { fireEvent.change(input, { target: { files: names.map(picture) } }); });
}
const leaked = () => created.filter((u) => !revoked.includes(u));

describe('upload previews never leak an object URL (M13-H19)', () => {
  it('EditPropertyModal: previews still open when the modal unmounts are revoked', async () => {
    const { container, unmount } = renderWithAuth(<EditPropertyModal isOpen onClose={() => {}} token={TOKEN} property={PROPERTY} />);
    await pick(container, ['a.png', 'b.png']);
    expect(created.length).toBeGreaterThanOrEqual(2);
    expect(revoked).toEqual([]);
    unmount();
    expect(leaked()).toEqual([]);
  });

  it('AddPropertyModal: previews still open when the modal unmounts are revoked', async () => {
    const { container, unmount } = renderWithAuth(<AddPropertyModal isOpen onClose={() => {}} token={TOKEN} />);
    await pick(container, ['a.png', 'b.png', 'c.png']);
    expect(created.length).toBeGreaterThanOrEqual(3);
    unmount();
    expect(leaked()).toEqual([]);
  });

  it('AddPropertyModal: closing the modal revokes its previews (they are not kept until it opens again)', async () => {
    const Host = () => {
      const [open, setOpen] = useState(true);
      return <><button type="button" data-testid="host-close" onClick={() => setOpen(false)}>close</button><AddPropertyModal isOpen={open} onClose={() => setOpen(false)} token={TOKEN} /></>;
    };
    const { container, getByTestId } = renderWithAuth(<Host />);
    await pick(container, ['a.png']);
    expect(leaked().length).toBeGreaterThanOrEqual(1);
    await act(async () => { fireEvent.click(getByTestId('host-close')); });
    expect(leaked()).toEqual([]);
  });
});
