// The memo rules the compose form checks before the server does (weespas/routers/memos.py validates them again),
// and the link rule MemoBar applies before rendering a memo's call-to-action.

export const TITLE_MAX = 120;
export const BODY_MAX = 1000;

/** Client-side mirror of the server's link rule: a relative path ("/…", not "//…") or an https URL. */
export function isAllowedMemoLink(url: string): boolean {
  if (/[\s\\]/.test(url)) return false;
  if (url.startsWith('/')) return !url.startsWith('//');
  try {
    const u = new URL(url);
    return u.protocol === 'https:' && !!u.hostname && !u.username && !u.password;
  } catch {
    return false;
  }
}
