/// <reference types="vite/client" />

declare global {
  interface ImportMetaEnv {
    readonly VITE_API_BASE_URL?: string;
    readonly VITE_MEDIA_ORIGINS?: string;
    /** The other origins the application calls (the Commerce API …): `connect-src` of the whole-application policy. */
    readonly VITE_CONNECT_ORIGINS?: string;
  }

  interface ImportMeta {
    readonly env: ImportMetaEnv;
  }
}
