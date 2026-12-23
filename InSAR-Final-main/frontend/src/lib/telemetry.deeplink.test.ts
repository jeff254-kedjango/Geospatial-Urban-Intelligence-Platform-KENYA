// M7 hardening (2026-12-05): a deep link selects a building only for a well-formed id. `?building=` (empty) used to
// parse as building 0 and open that building's analysis.
import { beforeEach, describe, expect, it, vi } from "vitest";

async function parse(search: string) {
  vi.resetModules();                                    // the module memoizes the first parse
  window.history.replaceState(null, "", `/${search}`);
  const { initTelemetryFromUrl } = await import("./telemetry");
  return initTelemetryFromUrl();
}

describe("deep-link building id", () => {
  beforeEach(() => window.history.replaceState(null, "", "/"));

  it.each([["?aoi=huruma&building=", null], ["?aoi=huruma&building=%20", null], ["?aoi=huruma&building=0x10", null],
           ["?aoi=huruma&building=1.5", null], ["?aoi=huruma&building=-3", null], ["?aoi=huruma&building=1e3", null],
           ["?aoi=huruma&building=abc", null], ["?aoi=huruma", null],
           ["?aoi=huruma&building=0", 0], ["?aoi=huruma&building=123", 123]])("%s → %s", async (search, want) => {
    const got = await parse(search as string);
    expect(got.aoi).toBe("huruma");
    expect(got.building).toBe(want);
    expect(window.location.search).toBe("");            // the integration parameters are stripped either way
  });
});

// UX sweep F-20 (2026-12-22): the sign-in hand-over travels in the fragment — never sent to a server, so in no access
// log and no Referer — and is stripped at once. The query form is still read (older links, the browser journeys).
describe("the hand-over token", () => {
  beforeEach(() => window.history.replaceState(null, "", "/"));

  async function open(url: string) {
    vi.resetModules();
    window.history.replaceState(null, "", url);
    const mod = await import("./telemetry");
    mod.initTelemetryFromUrl();
    return mod;
  }

  it("is read from the fragment and removed from the address", async () => {
    const mod = await open("/?view=identity&aoi=huruma#wt=tok-123");
    expect(mod.getTelemetryToken()).toBe("tok-123");
    expect(window.location.hash).toBe("");
    expect(window.location.search).toBe("?view=identity");                      // other parameters stay
    expect(window.location.href).not.toContain("tok-123");
  });

  it("keeps the rest of a fragment", async () => {
    const mod = await open("/#section=layers&wt=tok-9");
    expect(mod.getTelemetryToken()).toBe("tok-9");
    expect(window.location.hash).toBe("#section=layers");
  });

  it("still accepts the query form, and strips it", async () => {
    const mod = await open("/?view=3d&wt=tok-q");
    expect(mod.getTelemetryToken()).toBe("tok-q");
    expect(window.location.search).toBe("?view=3d");
  });

  it("the fragment wins when both are present", async () => {
    const mod = await open("/?wt=old#wt=new");
    expect(mod.getTelemetryToken()).toBe("new");
    expect(window.location.href).not.toMatch(/wt=/);
  });
});
