// The report dialog (AC-C13-2): a real modal — focus in, Tab trapped, Escape closes, focus back to the opener — that
// says a report hides nothing, refuses to send without a reason, and explains a refusal in words.
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import ReviewReportDialog from './ReviewReportDialog';
import { ModerationRequestError } from '../../api/reviewModeration';

function renderDialog(onSubmit = vi.fn().mockResolvedValue({}), onClose = vi.fn()) {
  const opener = document.createElement('button');
  opener.textContent = 'Report';
  document.body.appendChild(opener);
  opener.focus();
  const view = render(<MemoryRouter><ReviewReportDialog onSubmit={onSubmit} onClose={onClose} /></MemoryRouter>);
  return { onSubmit, onClose, opener, view };
}

describe('ReviewReportDialog', () => {
  it('moves focus in, says the review stays visible, and needs a reason before it sends', async () => {
    const { onSubmit } = renderDialog();
    expect(screen.getByTestId('review-report-reason-abusive')).toHaveFocus();
    expect(screen.getByTestId('review-report-dialog')).toHaveTextContent(/does not hide the review/);
    const send = screen.getByTestId('review-report-submit');
    expect(send).toBeDisabled();
    fireEvent.click(screen.getByTestId('review-report-reason-personal_information'));
    expect(send).toBeEnabled();
    fireEvent.click(send);
    await waitFor(() => expect(onSubmit).toHaveBeenCalledWith('personal_information', ''));
    expect(await screen.findByTestId('review-report-done')).toHaveTextContent('sent to the moderators');
    expect(screen.getByTestId('review-report-follow')).toHaveAttribute('href', '/trade/reviews/moderation');
  });

  it('Escape closes and focus returns to the opener', () => {
    const { onClose, opener, view } = renderDialog();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalled();
    view.unmount();
    expect(opener).toHaveFocus();
  });

  it('Tab from the last control wraps to the first (focus is trapped)', () => {
    renderDialog();
    fireEvent.click(screen.getByTestId('review-report-reason-spam'));
    const send = screen.getByTestId('review-report-submit');
    send.focus();
    fireEvent.keyDown(document, { key: 'Tab' });
    expect(screen.getByTestId('review-report-close')).toHaveFocus();
  });

  it('a refusal is explained in words (already reported)', async () => {
    renderDialog(vi.fn().mockRejectedValue(new ModerationRequestError(409, 'already-reported')));
    fireEvent.click(screen.getByTestId('review-report-reason-spam'));
    fireEvent.click(screen.getByTestId('review-report-submit'));
    expect(await screen.findByTestId('review-report-error')).toHaveTextContent('already reported this review');
    expect(screen.queryByTestId('review-report-done')).toBeNull();
  });
});
