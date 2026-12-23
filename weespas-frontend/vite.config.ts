/// <reference types="vitest" />
// vite.config.ts
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { ALLOW_LOOPBACK_BUILD_ENV, resolveImagePolicy } from './src/utils/buildImagePolicy';
import { SECURITY_HEADERS, applicationContentSecurityPolicy } from './src/utils/mediaPolicy';
import { isReactRouterModule, replaceRouterParseBase } from './src/utils/buildRouterParseBase';

const CSP_HEADER = 'Content-Security-Policy';
const CSP_REPORT_ONLY_HEADER = 'Content-Security-Policy-Report-Only';
/** The whole-application policy of a build, one line, beside its index.html. */
const REPORT_ONLY_POLICY_FILE = 'csp-report-only.txt';

/** `'sha256-…'` of every inline <script> of an index.html (the theme pre-paint) — the sources a script policy
 *  needs to let exactly those run. */
function inlineScriptHashes(html: string): string[] {
  const hashes: string[] = [];
  for (const match of html.matchAll(/<script(?![^>]*\ssrc=)[^>]*>([\s\S]*?)<\/script>/gi)) {
    if (match[1].trim() === '') continue;
    hashes.push(`'sha256-${crypto.createHash('sha256').update(match[1], 'utf8').digest('base64')}'`);
  }
  return hashes;
}

/** The policy in a built index.html's <meta http-equiv="Content-Security-Policy">, if any. */
function builtPolicy(indexHtml: string): string | undefined {
  try {
    const html = fs.readFileSync(indexHtml, 'utf8');
    return /<meta\s+http-equiv="Content-Security-Policy"\s+content="([^"]*)"/i.exec(html)?.[1];
  } catch {
    return undefined;
  }
}

/**
 * Delivers the image Content-Security-Policy (`img-src …`; see src/utils/mediaPolicy.ts).
 *
 * The policy is computed from the SAME configuration the application is built with
 * (VITE_API_BASE_URL, VITE_MEDIA_ORIGINS — read from Vite's own resolved environment, so it is
 * exactly what `import.meta.env` gives the page), in three places:
 *
 *   1. In index.html, as the first element of <head> — dev and production builds alike. The
 *      built `dist/index.html` therefore carries its own policy wherever it is hosted; no
 *      static host has to be configured for it to take effect.
 *   2. As a response header from `vite` (dev), computed from the same configuration.
 *   3. As a response header from `vite preview`, READ BACK from the built index.html — so the
 *      header can never differ from what the artifact itself declares. (A production host
 *      should send the same header: `scripts/image-csp.mjs render` writes it from the artifact
 *      and `… verify` compares the two; see deploy/weespas-frontend.conf.)
 *
 * When both the header and the <meta> are present the browser enforces both; they are equal.
 *
 * A BUILD has no default configuration (src/utils/buildImagePolicy.ts): `vite build` without
 * VITE_API_BASE_URL, or with a loopback / unusable value, fails here — before anything is
 * written — instead of producing an artifact that points at the developer's own machine. The
 * dev server keeps its local default.
 */
function imageContentSecurityPolicy(): Plugin {
  let outDir = 'dist';
  let policy = '';
  // The configuration the WHOLE-application policy is computed from (src/utils/mediaPolicy.ts,
  // applicationContentSecurityPolicy) — sent report-only by the preview server, see below.
  let applicationConfig = {
    apiBaseUrl: '', mediaOrigins: undefined as string | undefined, connectOrigins: undefined as string | undefined, selfHostedFonts: false,
  };
  return {
    name: 'weespas-image-csp',
    configResolved(config) {
      outDir = path.resolve(config.root, config.build.outDir);
      // Throws for a build that must not be made. ('serve' — the dev server, vitest and
      // `vite preview`, which takes its header from the artifact below — never throws.)
      const resolved = resolveImagePolicy({
        command: config.command,
        apiBaseUrl: config.env.VITE_API_BASE_URL,
        mediaOrigins: config.env.VITE_MEDIA_ORIGINS,
        allowLoopback: process.env[ALLOW_LOOPBACK_BUILD_ENV] === '1',
      });
      policy = resolved.policy;
      applicationConfig = {
        apiBaseUrl: resolved.apiBaseUrl,
        mediaOrigins: config.env.VITE_MEDIA_ORIGINS,
        connectOrigins: config.env.VITE_CONNECT_ORIGINS,
        selfHostedFonts: fs.existsSync(path.resolve(config.root, config.publicDir || 'public', SELF_HOSTED_FONTS_CSS)),
      };
    },
    transformIndexHtml(html) {
      // Written into the document here, not returned as a tag descriptor: Vite 6 serialises a
      // descriptor's attribute with `'` as `&#39;`, and everything that reads the artifact's policy
      // (builtPolicy above, scripts/image-csp.mjs, a host's config rendered from it) reads the
      // attribute text as it stands. In a double-quoted attribute `'self'` needs no escaping; a
      // policy holding a character that would is not a source list, and is refused.
      if (/["&<>]/.test(policy)) throw new Error(`image policy cannot be written to index.html: ${policy}`);
      const head = /<head(\s[^>]*)?>/i.exec(html);
      if (!head) throw new Error('index.html has no <head> to carry the image Content-Security-Policy');
      const at = head.index + head[0].length;
      return `${html.slice(0, at)}\n    <meta http-equiv="${CSP_HEADER}" content="${policy}">${html.slice(at)}`;
    },
    // A BUILD writes the whole-application policy beside its index.html (from the same configuration, with the hashes
    // of the inline scripts the built index.html really carries) — for the preview server above and for a host that
    // wants to send it report-only too (`Content-Security-Policy-Report-Only: <the file's one line>`).
    closeBundle() {
      const indexHtml = path.join(outDir, 'index.html');
      if (!fs.existsSync(indexHtml) || applicationConfig.apiBaseUrl === '') return;
      fs.writeFileSync(path.join(outDir, REPORT_ONLY_POLICY_FILE), `${applicationContentSecurityPolicy({
        ...applicationConfig, inlineScriptHashes: inlineScriptHashes(fs.readFileSync(indexHtml, 'utf8')),
      })}\n`);
    },
    configureServer(server) {
      server.middlewares.use((_req, res, next) => {
        res.setHeader(CSP_HEADER, policy);
        // No framing, a short Referer, no type sniffing (UX sweep F-01) — as a deployment's host sends them.
        for (const [name, value] of Object.entries(SECURITY_HEADERS)) res.setHeader(name, value);
        next();
      });
    },
    configurePreviewServer(server) {
      server.middlewares.use((_req, res, next) => {
        const built = builtPolicy(path.join(outDir, 'index.html'));
        if (built) res.setHeader(CSP_HEADER, built);
        for (const [name, value] of Object.entries(SECURITY_HEADERS)) res.setHeader(name, value);
        // The whole-application policy the BUILD computed for itself (closeBundle below), REPORT-ONLY: nothing is
        // refused; the browser raises `securitypolicyviolation` for what would be, and the journeys / the UX sweep
        // count the reports.
        try {
          const reportOnly = fs.readFileSync(path.join(outDir, REPORT_ONLY_POLICY_FILE), 'utf8').trim();
          if (reportOnly) res.setHeader(CSP_REPORT_ONLY_HEADER, reportOnly);
        } catch { /* an artifact built before this file existed: no report-only header */ }
        next();
      });
    },
  };
}

/** public/fonts/fonts.css — written by scripts/fetch_fonts.sh with the .woff2 files beside it. */
const SELF_HOSTED_FONTS_CSS = 'fonts/fonts.css';

/**
 * Self-hosted web fonts (UX sweep F-06). When public/fonts/fonts.css exists (scripts/fetch_fonts.sh was run and its
 * output committed), index.html no longer names the Google font hosts: the two `preconnect` links and the
 * stylesheet link are replaced by the local stylesheet and a preload of each Latin file, so the fonts come from the
 * application's own origin and are there for the first paint. When it does not exist, index.html is left as it is
 * — today's behaviour — and a BUILD says so once, clearly.
 */
function selfHostedFonts(): Plugin {
  let fontsCss: string | null = null;
  let isBuild = false;
  return {
    name: 'weespas-self-hosted-fonts',
    configResolved(config) {
      isBuild = config.command === 'build';
      const file = path.resolve(config.root, config.publicDir || 'public', SELF_HOSTED_FONTS_CSS);
      fontsCss = fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : null;
      if (fontsCss === null && isBuild) {
        config.logger.warn(
          '\n[fonts] public/fonts/fonts.css is missing: this build loads Nunito and Plus Jakarta Sans from '
          + 'fonts.googleapis.com / fonts.gstatic.com (a third-party request on every visit; the fallback face when '
          + 'that network is slow or blocked). Run scripts/fetch_fonts.sh once on a machine with network and commit '
          + 'public/fonts/ to self-host them.\n',
        );
      }
    },
    transformIndexHtml(html) {
      if (fontsCss === null) return html;
      // the Latin files (the first paint's text), one preload each
      const latin = new Set<string>();
      for (const block of fontsCss.split('/* ').slice(1)) {
        if (!block.startsWith('latin */')) continue;
        const url = /url\('(\/fonts\/[^']+\.woff2)'\)/.exec(block)?.[1];
        if (url) latin.add(url);
      }
      const links = [
        ...[...latin].map((url) => `<link rel="preload" href="${url}" as="font" type="font/woff2" crossorigin>`),
        `<link rel="stylesheet" href="/${SELF_HOSTED_FONTS_CSS}">`,
      ].join('\n    ');
      const without = html
        .replace(/[ \t]*<link rel="preconnect" href="https:\/\/fonts\.(googleapis|gstatic)\.com"[^>]*>\n?/g, '')
        .replace(/<link href="https:\/\/fonts\.googleapis\.com\/[^"]*" rel="stylesheet">/, links);
      if (without.includes('fonts.googleapis.com/css') || !without.includes(SELF_HOSTED_FONTS_CSS)) {
        throw new Error('index.html: the Google Fonts <link> was not found where the self-hosted fonts replace it');
      }
      return without;
    },
  };
}

/**
 * A build carries no loopback URL — not even react-router's inert URL-parsing placeholder
 * ("http://localhost"; see src/utils/buildRouterParseBase.ts). Builds only, react-router's own
 * modules only; scripts/image-csp.test.mjs checks the artifact.
 */
function routerParseBase(): Plugin {
  return {
    name: 'weespas-router-parse-base',
    apply: 'build',
    transform(code, id) {
      if (!isReactRouterModule(id)) return null;
      const replaced = replaceRouterParseBase(code);
      return replaced === null ? null : { code: replaced, map: null };
    },
  };
}

export default defineConfig({
  plugins: [react(), selfHostedFonts(), imageContentSecurityPolicy(), routerParseBase()],
  // Dev server on 5174 so it never collides with the InSAR frontend (5173).
  // The Weespas backend CORS allow-list already includes 5174; the app talks to
  // the backend via VITE_API_BASE_URL (dev default: http://127.0.0.1:8000/api/v1 — a build
  // has no default and must be given one; see the plugin above).
  // M17-A: the message catalogues are shared with the twin client and the Python services (PE/i18n/catalogues) —
  // the dev server may read that one directory outside this project.
  server: { port: 5174, fs: { allow: ['.', path.resolve(__dirname, '../i18n')] } },
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: './src/setupTests.ts',
    css: false,
    // One test worker per PHYSICAL core, not per hardware thread (2026-12-05). Vitest's default for a run is
    // availableParallelism() - 1: seven jsdom workers on this project's 4-core / 8-thread development laptop. The
    // interaction tests (userEvent typing ~70 characters through a controlled React form) are CPU-bound, so seven
    // workers on four cores stretched them from well under a second to 4.5–5 s against their 5 s budget, and a
    // different handful timed out on every full run while each file passed alone. Measured on that machine
    // (fe-flaky evidence in the M7 hardening record): the same file with 2 workers peaked at 2.2 s under load 17.
    // Assertions and timeouts are unchanged; `--maxWorkers` on the command line still overrides this.
    maxWorkers: Math.max(1, Math.floor((os.availableParallelism?.() ?? os.cpus().length) / 2)),
  },
});
