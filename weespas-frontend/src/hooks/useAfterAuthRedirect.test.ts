// UX sweep F-07: `next` is honoured after sign-in — and stays not an open redirect.
import { describe, expect, it } from 'vitest';
import { nextPathAfterAuth } from './useAfterAuthRedirect';

describe('nextPathAfterAuth', () => {
  it('resolves the values the application\'s own "Sign in" links carry', () => {
    expect(nextPathAfterAuth('trade')).toBe('/trade');
    expect(nextPathAfterAuth('trade/sell')).toBe('/trade/sell');
    expect(nextPathAfterAuth('markets')).toBe('/markets');
    expect(nextPathAfterAuth('markets/s%201%2Fx')).toBe('/markets/s%201%2Fx');
    expect(nextPathAfterAuth('/trade/orders')).toBe('/trade/orders');
    expect(nextPathAfterAuth('trade/orders/3f1c?tab=x')).toBe('/trade/orders/3f1c?tab=x');
    expect(nextPathAfterAuth('shop/@mama-mboga?branch=1')).toBe('/shop/@mama-mboga?branch=1');
  });

  it.each([
    null, undefined, '', 'insar',
    'https://evil.example/phish', 'http://evil.example', '//evil.example/phish', '/\\evil.example', '\\\\evil.example',
    'javascript:alert(1)', 'data:text/html,x', 'trade/../../admin', 'trade//evil.example', '/trade\\evil',
    'evil.example/trade', 'admin', 'staff', 'login', 'register', 'api/v1/auth/me', 'trade\n/x',
    'trade/%2F%2Fevil.example', 'trade/%5Cevil', 'mailto:x@y', 'trade:x',
    'x'.repeat(600),
  ])('refuses %j (the person lands on the home page)', (value) => {
    expect(nextPathAfterAuth(value as string | null | undefined)).toBeNull();
  });
});
