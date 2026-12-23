"""M13 D5 / BIM-H12 — the gateway's shared request limits and body sizes cover EVERY route the twin API serves
(deploy/insar-gateway.conf, the twin block; PE/twin/api/*).

The block is parsed as nginx would read it once enabled, and checked against the ROUTE INVENTORY of a running
application (every /v1 route FastAPI registered — M13, BIM / condition, contributions, identity, hazards):

  * every route falls in a location that carries the per-address zone (twin_api) AND the write zone (twin_api_write),
    answers 429, and proxies to the API with the /twin-api prefix removed;
  * the write zone is keyed on a map that is empty for reads: a read is never held to the write rate, and every
    write method the API serves is in the map;
  * the body size the gateway admits for a route is at least what the API accepts there and not a megabyte more —
    the M13 evidence uploads (11 MiB of JSON), the IFC upload (32 MiB), the contributed CSV, 256 KiB for the rest;
  * /readyz, /readyz/evidence, /readyz/bim, /healthz and the documentation are not routed;
  * the block is still commented out: exposure is the Owner's decision (OD-1); the rates are proposals (OD-14)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from PE.twin.api import condition, config, inspection
from PE.twin.contributions import contract as contributions

from .api_support import keys  # noqa: F401
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_m13_api import Pros

CONF = Path(__file__).resolve().parents[2] / "deploy" / "insar-gateway.conf"
PREFIX = "/twin-api"
SAMPLE = {"wsp_id": "wsp:building:01ARZ3NDEKTSV4RRFFQ69G5FAV", "name": "tileset.json"}
UUID = "3f2b8c1e-5d47-4a69-9b0a-7c1d2e3f4a5b"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def twin_block() -> tuple[str, list[str]]:
    """(the twin block with its comment marks removed, its raw lines)."""
    lines = CONF.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if "twin API (PE/twin/api" in line)
    end = next(i for i in range(start, len(lines)) if "Optional hard belt" in lines[i])
    raw = lines[start:end]
    return "\n".join(re.sub(r"^\s*# ?", "", line) for line in raw), raw


def size(text: str) -> int:
    m = re.fullmatch(r"(\d+)([kKmM]?)", text)
    return int(m.group(1)) * {"": 1, "k": 1024, "m": 1024 * 1024}[m.group(2).lower()]


class Location:
    def __init__(self, modifier: str, pattern: str, body: str):
        self.modifier, self.pattern, self.body = modifier, pattern, body
        self.zones = re.findall(r"^\s*limit_req\s+zone=(\w+)", body, re.M)
        self.status = re.findall(r"^\s*limit_req_status\s+(\d+);", body, re.M)
        self.max_body = [size(v) for v in re.findall(r"^\s*client_max_body_size\s+(\w+);", body, re.M)]
        self.proxy = re.findall(r"^\s*proxy_pass\s+(\S+);", body, re.M)
        self.rewrite = re.findall(r"^\s*rewrite\s+(\S+)\s+(\S+)\s+break;", body, re.M)

    def upstream_path(self, path: str) -> str:
        """Where nginx sends `path` (proxy_pass with a URI replaces the matched prefix; a rewrite … break rewrites)."""
        if self.rewrite:
            return re.sub(self.rewrite[0][0], self.rewrite[0][1].replace("$1", r"\1"), path)
        target = re.sub(r"^https?://[^/]+", "", self.proxy[0])
        return target + path[len(self.pattern):] if target else path


def locations(block: str) -> list[Location]:
    return [Location(m.group(1) or "", m.group(2), m.group(3))
            for m in re.finditer(r"^\s*location\s+(?:(=|~|\^~)\s+)?(\S+)\s*\{([^}]*)\}", block, re.M)]


def choose(locs: list[Location], path: str) -> Location | None:
    """nginx's choice: an exact location; else the first matching regular expression; else the longest prefix."""
    for loc in locs:
        if loc.modifier == "=" and loc.pattern == path:
            return loc
    for loc in locs:
        if loc.modifier == "~" and re.search(loc.pattern, path):
            return loc
    prefixes = [loc for loc in locs if loc.modifier in ("", "^~") and path.startswith(loc.pattern)]
    return max(prefixes, key=lambda loc: len(loc.pattern)) if prefixes else None


def concrete(template: str) -> str:
    return re.sub(r"\{(\w+)(?::\w+)?\}", lambda m: SAMPLE.get(m.group(1), UUID), template)


@pytest.fixture
def inventory(ops, keys, tmp_path):
    """Every (method, path template) the application serves, with every optional part configured."""
    for name in ("evidence", "bim", "tiles"):
        (tmp_path / name).mkdir()
    a = Pros(ops, keys, tmp_path / "evidence", env={"TWIN_BIM_ROOT": str(tmp_path / "bim")})
    try:
        yield sorted({(m, r.path) for r in a.app.routes for m in (getattr(r, "methods", None) or ()) if m not in ("HEAD", "OPTIONS")})
    finally:
        a.close()


def app_body_limit(path: str) -> int:
    per_path = {config.CONTRIBUTION_PATH: contributions.MAX_BYTES, condition.BIM_PATH: condition.bim_max_bytes(), **inspection.body_limits()}
    return per_path.get(path, config.MAX_BODY_BYTES)


def test_every_route_of_the_twin_api_has_its_gateway_zone_and_body_size(inventory):
    block, _raw = twin_block()
    locs = locations(block)
    assert len(locs) >= 5
    versioned = [(m, p) for m, p in inventory if p.startswith("/v1/")]
    # the inventory is the real one: the M13 routes and the BIM routes are in it
    assert {k for k in inspection.ROUTE_LIMITS if k[1].startswith("/v1/")} <= set(versioned)
    assert ("POST", condition.BIM_PATH) in versioned and ("POST", config.CONTRIBUTION_PATH) in versioned
    assert len(versioned) >= 20
    uncovered = []
    for method, template in versioned:
        path = PREFIX + concrete(template)
        loc = choose(locs, path)
        if loc is None:
            uncovered.append((method, template, "no location"))
            continue
        problems = []
        if "twin_api" not in loc.zones:
            problems.append("no per-address zone")
        if "twin_api_write" not in loc.zones:
            problems.append("no write zone")
        if loc.status != ["429"]:
            problems.append("limit_req_status is not 429")
        if loc.upstream_path(path) != concrete(template) or not (loc.proxy and loc.proxy[0].startswith("http://127.0.0.1:8005")):
            problems.append(f"proxied to {loc.proxy} as {loc.upstream_path(path)}")
        if len(loc.max_body) != 1:
            problems.append("no client_max_body_size")
        elif method in WRITE_METHODS:
            accepted = app_body_limit(template)
            if not accepted <= loc.max_body[0] < accepted + 1024 * 1024:
                problems.append(f"the gateway admits {loc.max_body[0]} bytes, the API {accepted}")
        if problems:
            uncovered.append((method, template, "; ".join(problems)))
    assert not uncovered, uncovered
    # the large bodies are admitted ONLY where the API accepts them
    large = {loc.pattern: loc.max_body[0] for loc in locs if loc.max_body and loc.max_body[0] > config.MAX_BODY_BYTES}
    for method, template in versioned:
        loc = choose(locs, PREFIX + concrete(template))
        if loc.pattern in large and method in WRITE_METHODS:
            assert app_body_limit(template) > config.MAX_BODY_BYTES, (method, template)
    assert len(large) == 3


def test_the_zones_are_declared_and_a_read_is_never_held_to_the_write_rate(inventory):
    block, _raw = twin_block()
    zones = {name: (key, int(rate), unit) for key, name, rate, unit in
             re.findall(r"limit_req_zone\s+(\S+)\s+zone=(\w+):\w+\s+rate=(\d+)r/([sm]);", block)}
    used = {z for loc in locations(block) for z in loc.zones}
    assert used == set(zones) == {"twin_api", "twin_api_write"}
    assert zones["twin_api"][0] == "$binary_remote_addr"
    key = zones["twin_api_write"][0]
    m = re.search(r"map\s+\$request_method\s+" + re.escape(key) + r"\s*\{([^}]*)\}", block)
    assert m, "the write zone's key is not a map on the request method"
    entries = dict(re.findall(r"(\S+)\s+(\S+);", m.group(1)))
    assert entries.pop("default") == '""'                                   # a read has no key: it is not counted
    assert set(entries.values()) == {"$binary_remote_addr"}
    served_writes = {method for method, path in inventory if path.startswith("/v1/") and method in WRITE_METHODS}
    assert served_writes and served_writes <= set(entries)                   # every write method the API serves is keyed
    assert "GET" not in entries and "HEAD" not in entries
    # per address the write rate is the stricter one
    per_minute = lambda z: zones[z][1] * (60 if zones[z][2] == "s" else 1)  # noqa: E731
    assert per_minute("twin_api_write") < per_minute("twin_api")


def test_what_must_stay_internal_is_not_routed_and_the_block_is_not_enabled(inventory):
    block, raw = twin_block()
    locs = locations(block)
    internal = [p for _m, p in inventory if not p.startswith("/v1/")]
    assert {"/readyz", "/healthz", "/readyz/evidence"} <= set(internal)
    for path in internal + ["/docs", "/redoc", "/openapi.json", "/metrics"]:
        assert choose(locs, PREFIX + path) is None, path
    assert all(line.strip() == "" or line.lstrip().startswith("#") for line in raw)      # OD-1: commented until the Owner decides
    assert "OD-14" in block and "PROPOSED" in block
    # nothing outside the commented block routes the twin API either
    live = "\n".join(line for line in CONF.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#"))
    assert "twin-api" not in live and ":8005" not in live
