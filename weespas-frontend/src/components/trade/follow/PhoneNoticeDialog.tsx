// The notice a person confirms BEFORE a subscription to a shop takes effect (Owner direction of 2026-12-22):
// subscribing lets the shop see their phone number, and unsubscribing or blocking the shop withdraws it at any time.
//
// A modal (the shop floor's SfDialog: role="dialog", aria-modal, labelled by its title; focus moves in — onto
// "Cancel", so Enter never subscribes by accident — Tab stays inside, Escape cancels, focus returns to the button
// that opened it). Cancel / Escape / the backdrop send NOTHING: no subscription is made. The text is the server's
// (versioned); the Confirm button is disabled until that text is on the screen.
import React from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router';
import type { PhoneNotice } from '../../../api/contactVisibility';
import Icon from '../../ui/Icon';
import { SfDialog } from '../../shopfloor/ui';
import '../../shopfloor/shopfloor.css';
import './follow.css';

interface Props {
  shopName: string;
  /** The server's notice; undefined while it loads. */
  notice: PhoneNotice | undefined;
  /** The notice could not be loaded: nothing can be confirmed. */
  loadFailed?: boolean;
  busy: boolean;
  error: string | null;
  onConfirm: () => void;
  onCancel: () => void;
}

const PhoneNoticeDialog: React.FC<Props> = ({ shopName, notice, loadFailed = false, busy, error, onConfirm, onCancel }) =>
  createPortal(
    <div className="pv-layer" data-testid="phone-notice-layer" onPointerDown={(e) => e.stopPropagation()}>
      <SfDialog testId="phone-notice-dialog" title={notice?.title ?? 'This shop will see your phone number'}
                onCancel={busy ? () => undefined : onCancel} badge={<Icon name="phone" size={24} />}>
        <p className="sf-dialog__text pv-notice__shop" data-testid="phone-notice-shop">
          You are subscribing to <strong>{shopName}</strong>.
        </p>
        {notice ? (
          <div data-testid="phone-notice-body">
            {notice.body.map((line) => <p key={line} className="sf-dialog__text">{line}</p>)}
            <p className="sf-dialog__text">
              You can see who can see your number, and withdraw it, under{' '}
              <Link to={notice.manage_path} data-testid="phone-notice-manage" onClick={onCancel}>Who can see my number</Link>.
            </p>
          </div>
        ) : loadFailed ? (
          <p className="sf-dialog__error" role="alert" data-testid="phone-notice-unavailable">
            The notice could not be loaded, so nothing can be confirmed. You have not subscribed. Please try again.
          </p>
        ) : (
          <p className="sf-dialog__text" role="status" data-testid="phone-notice-loading">Loading the notice…</p>
        )}
        {error ? <p className="sf-dialog__error" role="alert" data-testid="phone-notice-error">{error}</p> : null}
        <div className="sf-dialog__actions">
          <button type="button" className="sf-btn" data-testid="phone-notice-cancel" onClick={onCancel} disabled={busy}>
            {notice?.cancel_label ?? 'Cancel'}
          </button>
          <button type="button" className="sf-btn sf-btn--primary" data-testid="phone-notice-confirm" onClick={onConfirm}
                  disabled={busy || !notice} aria-busy={busy || undefined}>
            {busy ? 'Subscribing…' : (notice?.confirm_label ?? 'Subscribe and share my number')}
          </button>
        </div>
      </SfDialog>
    </div>,
    document.body,
  );

export default PhoneNoticeDialog;
