// The trusted-media-origin policy: the cases it shares with the backends, and the img-src
// Content-Security-Policy built from the same configuration.
import { describe, it, expect } from 'vitest';
import {
  LOCAL_IMAGE_SCHEMES,
  MAP_TILE_ORIGINS,
  configuredMediaOrigins,
  contentSecurityPolicy,
  imgSrcSources,
  trustedMediaOrigins,
  trustedMediaUrlFor,
  type MediaTrustConfig,
} from './mediaPolicy';
import vectors from './trustedMedia.vectors.json';
import { readText } from '../test-utils/themeCss';

interface VectorCase {
  config: string;
  url: string;
  frontend: string | null;
  backend: boolean;
  why: string;
}
const CONFIGS = vectors.configs as Record<string, MediaTrustConfig>;
const CASES = vectors.cases as VectorCase[];

describe('shared policy vectors (the same file the weespas and commerce backends are tested against)', () => {
  it('covers every kind of case', () => {
    expect(CASES.length).toBeGreaterThanOrEqual(90);
    expect(CASES.filter((c) => c.frontend !== null && c.backend).length).toBeGreaterThan(8);
    expect(CASES.filter((c) => c.frontend !== null && !c.backend).length).toBeGreaterThan(5);
    expect(CASES.filter((c) => c.frontend === null).length).toBeGreaterThan(60);
    for (const c of CASES) expect(CONFIGS[c.config], c.config).toBeDefined();
  });

  it.each(CASES.map((c) => [`[${c.config}] ${c.why}`, c] as const))('%s', (_label, c) => {
    const result = trustedMediaUrlFor(c.url, CONFIGS[c.config]);
    expect(result ?? null).toBe(c.frontend);
    if (result !== undefined) {
      // Whatever is returned is on a trusted origin, is http(s), and carries no credentials.
      const parsed = new URL(result);
      expect(trustedMediaOrigins(CONFIGS[c.config]).has(parsed.origin)).toBe(true);
      expect(['http:', 'https:']).toContain(parsed.protocol);
      expect(parsed.username + parsed.password).toBe('');
      // …and checking it again changes nothing (TrustedImage re-checks a URL it is handed).
      expect(trustedMediaUrlFor(result, CONFIGS[c.config])).toBe(result);
    }
  });

  it('the backend is never looser than the frontend: nothing storable is refused by the page', () => {
    const storableButRefused = CASES.filter((c) => c.backend && c.frontend === null);
    expect(storableButRefused).toEqual([]);
  });
});

describe('configuredMediaOrigins', () => {
  it('keeps exact origins, in order, without duplicates', () => {
    expect(
      configuredMediaOrigins(' https://cdn.weespas.example , https://media.weespas.example:8443/,https://cdn.weespas.example'),
    ).toEqual(['https://cdn.weespas.example', 'https://media.weespas.example:8443']);
    expect(configuredMediaOrigins(undefined)).toEqual([]);
    expect(configuredMediaOrigins('')).toEqual([]);
  });

  it.each([
    '*',
    '*.weespas.example',
    'https://*.weespas.example',
    'https://*',
    'cdn.weespas.example',
    'https://cdn.weespas.example/images',
    'https://cdn.weespas.example/?x=1',
    'https://cdn.weespas.example/#x',
    'https://user:pw@cdn.weespas.example',
    'ftp://cdn.weespas.example',
    'data:',
    "'self'",
    "'unsafe-inline'",
    'https:',
    'https://',
    'https://[::1]',
    'https://cdn.weespas.example;script-src *',
    'https://cdn.weespas.example script-src',
  ])('ignores %j — it can neither widen the policy nor inject into the CSP', (entry) => {
    expect(configuredMediaOrigins(entry)).toEqual([]);
    expect(contentSecurityPolicy({ apiBaseUrl: '/api/v1', mediaOrigins: entry })).toBe(
      contentSecurityPolicy({ apiBaseUrl: '/api/v1' }),
    );
  });
});

describe('img-src Content-Security-Policy', () => {
  const TILES = 'https://a.tile.openstreetmap.org https://b.tile.openstreetmap.org https://c.tile.openstreetmap.org';

  it('local development: the page, the API on its own port, the map tiles, data: and blob:', () => {
    expect(contentSecurityPolicy({ apiBaseUrl: 'http://127.0.0.1:8000/api/v1' })).toBe(
      `img-src 'self' http://127.0.0.1:8000 ${TILES} data: blob:`,
    );
  });

  it('API behind the page origin: \'self\' already covers it', () => {
    expect(contentSecurityPolicy({ apiBaseUrl: '/api/v1' })).toBe(`img-src 'self' ${TILES} data: blob:`);
  });

  it('split hosts with configured media origins', () => {
    expect(
      contentSecurityPolicy({
        apiBaseUrl: 'https://api.weespas.example/api/v1',
        mediaOrigins: 'https://cdn.weespas.example, https://media.weespas.example:8443',
      }),
    ).toBe(
      `img-src 'self' https://api.weespas.example https://cdn.weespas.example https://media.weespas.example:8443 ${TILES} data: blob:`,
    );
  });

  it('declares img-src and nothing else, so no other resource type is restricted or loosened', () => {
    const policy = contentSecurityPolicy({ apiBaseUrl: 'https://api.weespas.example/api/v1', mediaOrigins: 'https://cdn.weespas.example' });
    expect(policy.split(';')).toHaveLength(1);
    expect(policy.startsWith('img-src ')).toBe(true);
    expect(policy).not.toMatch(/default-src|script-src|style-src|connect-src|font-src|frame-src|unsafe/);
  });

  it.each([
    ['dev', { apiBaseUrl: 'http://127.0.0.1:8000/api/v1' }],
    ['proxied', { apiBaseUrl: '/api/v1' }],
    ['cdn', { apiBaseUrl: 'https://api.weespas.example/api/v1', mediaOrigins: 'https://cdn.weespas.example' }],
    ['hostile list', { apiBaseUrl: '/api/v1', mediaOrigins: "*, https://*.evil.example, https:, 'unsafe-inline', evil.example" }],
    ['unusable API base', { apiBaseUrl: 'javascript:alert(1)' }],
  ])('%s: never a wildcard, a bare scheme that reaches the network, or an unknown host', (_name, config) => {
    const sources = imgSrcSources(config);
    for (const source of sources) {
      expect(source).not.toContain('*');
      expect(['https:', 'http:', 'ws:', 'wss:', 'filesystem:', 'mediastream:']).not.toContain(source);
      if (/^https?:\/\//.test(source)) expect(new URL(source).origin).toBe(source); // an exact origin, no path
    }
    // The only scheme sources are the two that cannot make a request.
    expect(sources.filter((s) => /^[a-z]+:$/.test(s)).sort()).toEqual([...LOCAL_IMAGE_SCHEMES].sort());
    expect(sources).not.toContain('https://images.unsplash.com'); // seed data is not a trusted origin
    expect(sources.join(' ')).not.toContain('evil.example');
  });

  it('allows exactly what the page-side check trusts, plus the map tiles and the two local schemes', () => {
    for (const [name, config] of Object.entries(CONFIGS)) {
      const page = new URL(config.pageUrl).origin;
      const fromCsp = imgSrcSources(config)
        .map((source) => (source === "'self'" ? page : source))
        .filter((source) => !MAP_TILE_ORIGINS.includes(source) && !LOCAL_IMAGE_SCHEMES.includes(source));
      expect(new Set(fromCsp), name).toEqual(new Set(trustedMediaOrigins(config)));
    }
  });
});

// The map components choose the tile server; the CSP must allow exactly those origins. This
// fails if a map starts using a tile URL the policy does not list (tiles would silently stop
// loading in production), without anyone having to remember the two are connected.
describe('map tile origins', () => {
  const mapSources = import.meta.glob('/src/components/map/*.tsx', { query: '?raw', import: 'default', eager: true }) as Record<
    string,
    string
  >;

  it('every tile URL used by a map component is covered by MAP_TILE_ORIGINS', () => {
    const templates = Object.entries(mapSources)
      .filter(([path]) => !path.includes('.test.'))
      .flatMap(([, code]) => [...code.matchAll(/tileLayer\(\s*['"`]([^'"`]+)['"`]/g)].map((m) => m[1]));
    expect(templates.length).toBeGreaterThanOrEqual(3); // PropertyMap, PropertyLocationMap, BuildingConfirmMap

    const used = new Set<string>();
    for (const template of templates) {
      // Leaflet's default `subdomains` option is "abc".
      for (const s of template.includes('{s}') ? ['a', 'b', 'c'] : ['']) {
        used.add(new URL(template.replace('{s}', s).replace(/\{[a-z]\}/g, '0')).origin);
      }
    }
    expect([...used].sort()).toEqual([...MAP_TILE_ORIGINS].sort());
  });

  it('no map component overrides the subdomains the policy assumes', () => {
    for (const [path, code] of Object.entries(mapSources)) {
      expect(/\bsubdomains\s*:/.test(code), path).toBe(false);
    }
  });
});

// UX sweep F-01 (2026-12-22): the headers a host sends with the application, and the whole-application policy.
describe('security headers and the whole-application policy', () => {
  it('SECURITY_HEADERS refuse framing, shorten the Referer and forbid sniffing — and equal the host snippet', async () => {
    const { SECURITY_HEADERS } = await import('./mediaPolicy');
    expect(SECURITY_HEADERS).toEqual({
      'X-Frame-Options': 'DENY',
      'Referrer-Policy': 'strict-origin-when-cross-origin',
      'X-Content-Type-Options': 'nosniff',
    });
    const snippet = readText('../deploy/snippets/frontend-security-headers.conf');
    const sent = Object.fromEntries([...snippet.matchAll(/^add_header\s+(\S+)\s+"([^"]*)"\s+always;$/gm)].map((m) => [m[1], m[2]]));
    expect(sent).toEqual(SECURITY_HEADERS);
    // the reference host config includes the snippet wherever it sets headers
    const host = readText('../deploy/weespas-frontend.conf');
    const live = host.split('\n').filter((line: string) => !line.trim().startsWith('#')).join('\n');
    expect(live.match(/include snippets\/frontend-security-headers\.conf;/g)).toHaveLength(live.match(/include snippets\/weespas-image-csp\.conf;/g)!.length);
  });

  it('the whole-application policy names every origin class once and nothing wider', async () => {
    const { applicationContentSecurityPolicy, imgSrcSources } = await import('./mediaPolicy');
    const config = {
      apiBaseUrl: 'https://api.weespas.example/api/v1', mediaOrigins: 'https://cdn.weespas.example',
      connectOrigins: 'https://commerce.weespas.example, not-an-origin', inlineScriptHashes: ["'sha256-AAAA'"],
    };
    const directives = Object.fromEntries(applicationContentSecurityPolicy(config).split('; ').map((d) => {
      const [name, ...sources] = d.split(' ');
      return [name, sources];
    }));
    expect(directives['default-src']).toEqual(["'self'"]);
    expect(directives['script-src']).toEqual(["'self'", "'sha256-AAAA'"]);                 // no 'unsafe-inline', no 'unsafe-eval'
    expect(directives['connect-src']).toEqual(["'self'", 'https://api.weespas.example', 'https://commerce.weespas.example']);
    expect(directives['img-src']).toEqual(imgSrcSources(config));                          // the enforced image policy, unchanged
    expect(directives['media-src']).toEqual(["'self'", 'https://api.weespas.example', 'https://cdn.weespas.example', 'blob:', 'data:']);
    expect(directives['font-src']).toEqual(["'self'", 'https://fonts.gstatic.com', 'data:']);
    expect(directives['style-src']).toEqual(["'self'", "'unsafe-inline'", 'https://fonts.googleapis.com']);
    expect(directives['object-src']).toEqual(["'none'"]);
    expect(directives['frame-src']).toEqual(["'none'"]);
    expect(directives['frame-ancestors']).toEqual(["'none'"]);
    expect(directives['base-uri']).toEqual(["'self'"]);
    expect(directives['form-action']).toEqual(["'self'"]);
    // no wildcard, no scheme-wide network source anywhere
    for (const [name, sources] of Object.entries(directives)) {
      for (const source of sources as string[]) {
        expect(source, name).not.toMatch(/^\*|^https?:$|^wss?:$/);
      }
    }
    // an API on the frontend's own origin: 'self' covers it
    expect(applicationContentSecurityPolicy({ apiBaseUrl: '/api/v1' })).toContain("connect-src 'self';");
  });
});
