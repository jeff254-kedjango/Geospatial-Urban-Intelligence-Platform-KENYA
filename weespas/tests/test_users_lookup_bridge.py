"""Commerce → weespas user-summary bridge (§8 Chunk C+).

Load-bearing properties:
  1. The S2S secret is REQUIRED — missing / mismatched → 401; unset config → 503 (fail-closed).
  2. A valid call returns display_name + avatar for each existing user — and NEVER a phone number (Owner
     direction of 2026-12-22: this bridge names people on a shop's Viewing Card, and presence carries no
     number; the retired setting "share my phone number with shops" releases nothing). Missing users are
     simply absent (the caller de-dups against its input).
  3. Duplicate uuids in the request collapse to ONE row in the response.
  4. The uuid list is capped (413/422 above the cap) — a rogue caller can't turn this into
     a bulk exfiltration primitive.
  5. NOT reachable with a user-scoped bearer — the endpoint takes ONLY the shared secret.
     (No user auth path; a browser can never reach it.)
"""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from PE.weespas.core.config import settings
from PE.weespas.core.database import Base, get_db
from PE.weespas.main import app
from PE.weespas.models.user import User, UserRole


URL = "/api/v1/commerce/users/lookup"
GOOD_SECRET = "s2s-test-secret"


@pytest.fixture
def env(monkeypatch):
    """Configure a fresh in-memory DB and set the shared secret to a known value. Every test
    starts with the bridge ENABLED unless a specific test overrides `commerce_users_lookup_secret`."""
    monkeypatch.setattr(settings, "commerce_users_lookup_secret", GOOD_SECRET)
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    def _override_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[get_db] = _override_db
    yield db
    app.dependency_overrides.pop(get_db, None)
    db.close()


def _user(db, name="Alice", avatar=None, phone_suffix="00000001"):
    u = User(
        id=str(uuid.uuid4()), name=name, email=f"{name.lower()}-{uuid.uuid4().hex[:6]}@t.co",
        phone=f"+2547{phone_suffix}", hashed_password="x", role=UserRole.USER,
        avatar=avatar,
    )
    db.add(u)
    db.commit()
    return u


def _headers(secret=GOOD_SECRET):
    return {"X-Service-Secret": secret} if secret is not None else {}


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

class TestAuth:
    def test_missing_secret_401(self, env):
        u = _user(env)
        with TestClient(app) as c:
            r = c.post(URL, json={"uuids": [u.id]}, headers={})
        assert r.status_code == 401

    def test_wrong_secret_401(self, env):
        u = _user(env)
        with TestClient(app) as c:
            r = c.post(URL, json={"uuids": [u.id]}, headers=_headers("wrong-secret"))
        assert r.status_code == 401

    def test_config_unset_503(self, env, monkeypatch):
        """Fail-closed: if the secret is unset, the endpoint disables itself entirely — a dev
        environment must never silently accept the wrong secret because we forgot to configure it."""
        monkeypatch.setattr(settings, "commerce_users_lookup_secret", "")
        u = _user(env)
        with TestClient(app) as c:
            r = c.post(URL, json={"uuids": [u.id]}, headers=_headers("anything"))
        assert r.status_code == 503

    @pytest.mark.parametrize("header", [
        "s\u00e9cret-with-a-non-ascii-letter".encode("latin-1"),      # é as one Latin-1 byte
        "\u2603 snowman".encode("utf-8"),                             # UTF-8 bytes (read by the server as Latin-1)
        GOOD_SECRET.encode() + b"\xff",                               # the right secret plus one high byte
    ], ids=["latin-1", "utf-8", "good-plus-high-byte"])
    def test_a_non_ascii_secret_header_is_a_plain_401_not_a_500(self, env, header):
        """hmac.compare_digest refuses two str values when one holds a non-ASCII character (TypeError): until
        2026-12-22 such a header answered 500. It is a wrong secret like any other."""
        u = _user(env)
        with TestClient(app, raise_server_exceptions=False) as c:
            r = c.post(URL, json={"uuids": [u.id]}, headers={"X-Service-Secret": header})
        assert r.status_code == 401, r.text
        assert r.json() == {"detail": "Invalid service credentials"}

    def test_a_non_ascii_configured_secret_still_compares(self, env, monkeypatch):
        monkeypatch.setattr(settings, "commerce_users_lookup_secret", "cl\u00e9-de-service-0123456789")
        u = _user(env)
        with TestClient(app, raise_server_exceptions=False) as c:
            assert c.post(URL, json={"uuids": [u.id]}, headers=_headers("wrong")).status_code == 401
            ok = c.post(URL, json={"uuids": [u.id]},
                        headers={"X-Service-Secret": "cl\u00e9-de-service-0123456789".encode("utf-8")})
        # (a UTF-8 header is read by the server as Latin-1 text, so it is not the configured value: refused, not 500)
        assert ok.status_code == 401

    def test_no_user_token_path(self, env):
        """The endpoint does NOT accept a user bearer as an alternative auth path — it's S2S
        only. A user token in Authorization is ignored; without the shared secret we still 401."""
        u = _user(env)
        with TestClient(app) as c:
            r = c.post(
                URL, json={"uuids": [u.id]},
                headers={"Authorization": "Bearer some-user-token"},
            )
        assert r.status_code == 401


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------

class TestLookup:
    def test_returns_summary_for_existing_uuid(self, env):
        u = _user(env, name="Alice", avatar="/uploads/a.png", phone_suffix="00000010")
        with TestClient(app) as c:
            r = c.post(URL, json={"uuids": [u.id]}, headers=_headers())
        assert r.status_code == 200, r.text
        items = r.json()["items"]
        assert len(items) == 1
        assert items[0]["uuid"] == u.id
        assert items[0]["display_name"] == "Alice"
        assert items[0]["avatar_url"] == "/uploads/a.png"
        # Owner direction of 2026-12-22: the bridge has no phone field at all.
        assert "phone" not in items[0] and "+254700000010" not in r.text

    def test_no_phone_leaves_this_bridge_whatever_the_retired_setting_says(self, env):
        """Until 2026-12-22: "phone leaves Weespas only with the explicit setting" (the sharing account's number
        was returned). Now: nobody's number is returned here — with the old flag ON or OFF."""
        silent = _user(env, name="Silent", phone_suffix="00000011")
        sharing = _user(env, name="Sharing", phone_suffix="00000012")
        sharing.share_phone_with_shops = True                    # a row that still carries the retired setting
        env.commit()
        with TestClient(app) as c:
            r = c.post(URL, json={"uuids": [silent.id, sharing.id]}, headers=_headers())
            assert r.status_code == 200, r.text
            by_id = {i["uuid"]: i for i in r.json()["items"]}
            assert set(by_id) == {silent.id, sharing.id}
            assert all(set(i) == {"uuid", "display_name", "avatar_url"} for i in by_id.values())
            assert "+2547000000" not in r.text and "0000001" not in r.text       # nowhere in the answer

    def test_missing_user_is_absent(self, env):
        u = _user(env)
        ghost_id = str(uuid.uuid4())
        with TestClient(app) as c:
            r = c.post(URL, json={"uuids": [u.id, ghost_id]}, headers=_headers())
        assert r.status_code == 200
        items = r.json()["items"]
        # Only the real user comes back; the caller diffs to see that ghost_id had no summary.
        assert len(items) == 1
        assert items[0]["uuid"] == u.id

    def test_avatar_null_survives(self, env):
        # A user with no avatar returns avatar_url: null (not missing key).
        u = _user(env, avatar=None)
        with TestClient(app) as c:
            r = c.post(URL, json={"uuids": [u.id]}, headers=_headers())
        assert r.status_code == 200
        assert r.json()["items"][0]["avatar_url"] is None

    def test_duplicate_uuids_collapse(self, env):
        u = _user(env)
        with TestClient(app) as c:
            r = c.post(URL, json={"uuids": [u.id, u.id, u.id]}, headers=_headers())
        assert r.status_code == 200
        assert len(r.json()["items"]) == 1

    def test_many_users_one_query(self, env):
        # 5 users, one call → 5 rows in stable order (id order, not input order — we don't guarantee
        # the caller's order, only that missing users are absent).
        ids = []
        for i in range(5):
            u = _user(env, name=f"U{i}", phone_suffix=f"1000000{i}")
            ids.append(u.id)
        with TestClient(app) as c:
            r = c.post(URL, json={"uuids": ids}, headers=_headers())
        assert r.status_code == 200
        assert len(r.json()["items"]) == 5


# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------

class TestBounds:
    def test_empty_list_422(self, env):
        # Zero uuids is not a legal request — the caller has nothing to look up.
        with TestClient(app) as c:
            r = c.post(URL, json={"uuids": []}, headers=_headers())
        assert r.status_code == 422

    def test_over_cap_422(self, env):
        # 101 uuids exceeds the 100 cap → validation error before the query runs.
        oversized = [str(uuid.uuid4()) for _ in range(101)]
        with TestClient(app) as c:
            r = c.post(URL, json={"uuids": oversized}, headers=_headers())
        assert r.status_code == 422


# ---------------------------------------------------------------------------
# The bridge's secret in the settings validation (hardening round 2026-12-22)
# ---------------------------------------------------------------------------

class TestSecretSettings:
    """COMMERCE_USERS_LOOKUP_SECRET opens a route that is reachable from the internet. Until 2026-12-22 the settings
    validation did not look at it: production accepted a short one, and one equal to an introspection secret (the
    key of the internal doors)."""
    _BASE = dict(_env_file=None, database_url="sqlite://", secret_key="k" * 48)
    _LONG = "a-long-random-service-secret-0123456789-abcdef"

    def test_production_refuses_a_short_lookup_secret(self):
        from PE.weespas.core.config import Settings
        with pytest.raises(ValueError, match="COMMERCE_USERS_LOOKUP_SECRET must be at least 32"):
            Settings(**self._BASE, app_env="production", commerce_users_lookup_secret="short")
        Settings(**self._BASE, app_env="test", commerce_users_lookup_secret="short")       # a local stack may

    @pytest.mark.parametrize("other", ["commerce_introspection_secret", "insar_introspection_secret",
                                       "twin_introspection_secret", "metrics_token"])
    def test_the_lookup_secret_must_differ_from_the_secrets_of_the_internal_doors(self, other):
        from PE.weespas.core.config import Settings
        with pytest.raises(ValueError, match="COMMERCE_USERS_LOOKUP_SECRET must differ"):
            Settings(**self._BASE, app_env="test", commerce_users_lookup_secret=self._LONG, **{other: self._LONG})

    def test_distinct_long_secrets_are_accepted_and_an_unset_one_disables_the_bridge(self):
        from PE.weespas.core.config import Settings
        s = Settings(**self._BASE, app_env="test", commerce_users_lookup_secret=self._LONG,
                     commerce_introspection_secret=self._LONG + "-other")
        assert s.commerce_users_lookup_secret == self._LONG
        assert Settings(**self._BASE, app_env="test").commerce_users_lookup_secret == ""
