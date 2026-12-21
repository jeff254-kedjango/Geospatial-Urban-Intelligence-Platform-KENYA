// Money as words — the one formatter of Commerce amounts (integer minor units → "KES 1,200.50"). Its own module
// (2026-12-21) so a surface that only shows prices (the trade page's product cards) does not pull the whole
// shop-operations client in with it; opsText re-exports it for every existing caller.
import { centsToMajor } from '../../../api/commerce';

export function formatMoney(cents: number, currency: string): string {
  const [whole, fraction] = centsToMajor(Math.abs(cents)).split('.');
  const grouped = Number(whole).toLocaleString('en-KE');
  return `${cents < 0 ? '−' : ''}${currency} ${grouped}${fraction ? `.${fraction.padEnd(2, '0')}` : ''}`;
}
