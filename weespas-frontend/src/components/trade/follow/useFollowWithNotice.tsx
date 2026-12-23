// The ONE way a follow starts in this client (storefront, shop hover card): pressing Follow / Notify opens the
// phone-number notice; only "Subscribe and share my number" sends the subscription, with the version of the notice
// that was on the screen. Pressing the button while following unsubscribes at once (withdrawal is never delayed by
// a dialog). Nothing is optimistic: the button says "Following" only after the server recorded the subscription.
import React, { useCallback, useState } from 'react';
import { contactVisibilityErrorText, ContactVisibilityError, type PhoneNotice } from '../../../api/contactVisibility';
import type { CommerceSession } from '../../../api/commerce';
import { usePhoneNotice, useSetShopFollow } from '../../../hooks/useContactVisibility';
import PhoneNoticeDialog from './PhoneNoticeDialog';

interface Options {
  session: CommerceSession | null;
  shopId: string;
  shopName: string;
  following: boolean;
  /** After the server recorded a subscription or an unsubscription. */
  onDone?: (following: boolean) => void;
}

export function useFollowWithNotice({ session, shopId, shopName, following, onDone }: Options): {
  /** The Follow / Following button's handler. */
  press: () => void;
  pending: boolean;
  /** Why the last unsubscribe failed (a subscribe failure is shown in the dialog). */
  error: string | null;
  /** Render somewhere in the tree (it portals to the body). */
  dialog: React.ReactNode;
} {
  const [open, setOpen] = useState(false);
  const [dialogError, setDialogError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [newer, setNewer] = useState<PhoneNotice | null>(null);       // the server said the notice changed
  const noticeQuery = usePhoneNotice(session, open);
  const mutation = useSetShopFollow(session);
  const notice = newer ?? noticeQuery.data;

  const close = useCallback(() => { setOpen(false); setDialogError(null); setNewer(null); }, []);

  const press = useCallback(() => {
    if (!session || !shopId || mutation.isPending) return;
    setError(null);
    if (!following) { setOpen(true); return; }
    mutation.mutate({ shopId, follow: false }, {
      onSuccess: (r) => onDone?.(r.following),
      onError: (err) => setError(contactVisibilityErrorText(err)),
    });
  }, [session, shopId, following, mutation, onDone]);

  const confirm = useCallback(() => {
    if (!session || !notice || mutation.isPending) return;
    setDialogError(null);
    mutation.mutate({ shopId, follow: true, noticeVersion: notice.version }, {
      onSuccess: (r) => { close(); onDone?.(r.following); },
      onError: (err) => {
        // the notice changed since it was loaded: show the new text, and ask again — nothing was subscribed
        if (err instanceof ContactVisibilityError && err.code === 'phone-notice-required' && err.notice) setNewer(err.notice);
        setDialogError(contactVisibilityErrorText(err));
      },
    });
  }, [session, notice, mutation, shopId, close, onDone]);

  const dialog = open ? (
    <PhoneNoticeDialog shopName={shopName} notice={notice} loadFailed={!notice && noticeQuery.isError}
                       busy={mutation.isPending} error={dialogError} onConfirm={confirm} onCancel={close} />
  ) : null;

  return { press, pending: mutation.isPending, error, dialog };
}
