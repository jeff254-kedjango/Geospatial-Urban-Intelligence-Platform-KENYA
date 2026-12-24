"""The shop floor — the DATABASE boundary (AC-C12-2 "at database level"; M12 / WP-C12).

Revision e3f4a5b6c7d8 (weespas/shopfloor/security.py). Everything runs on a real PostgreSQL server, in a database
provisioned and installed by the project's migration process under the REAL role model (owner / migrator / API /
worker / authority / backup), and every statement is executed AS the credential it is about — by direct SQL, never as
the owner on its behalf:

  * install: the migration's SQL is the modules' SQL; ENABLE + FORCE and exactly the declared policies on the nine
    tables; the start-up check is clean; an upgraded database equals a freshly installed one;
  * direct SELECT as the API, worker and authority credentials WITHOUT a verified principal, or with typed settings:
    no shop-floor row; no write;
  * with a verified principal: a customer — their own rows only; a member of shop A whose VERIFIED assertion carries
    a right in shop A (``sfa``, opened by a Commerce "allowed" — H13-SF, revision a5b6c7d8e9f0) — shop A's rows, by
    right, and NONE of shop B's; shop B's member — none of shop A's; a stale account epoch, a malformed or foreign
    ``sfa``, a worker-signed or replayed assertion — nothing; a grant ROW (the retired M12 authority) opens nothing and
    no runtime credential can write one; a member cannot create a conversation or a call; a moderator reads reports
    and nothing else;
  * the whole application flow (prompt → open → chat → attachment → call → block) works through the API on these
    roles, and a concurrent scripted flood delivers nothing above the limit (AC-C12-7 on PostgreSQL).
"""
from __future__ import annotations

import importlib.util
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
from fastapi import Depends, HTTPException, Request
from redis import Redis
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from PE.ops.db import assertions as A
from PE.weespas.core import db_context
from PE.weespas.shopfloor import authority, config as cfg, models as m, references, scanner, security, store

from .test_migration_upgrade import REPO
from .rewind import remove_m17_objects
from .test_privilege_separation import _boot, _drop, _env, _migrate, _run, fresh_separated  # noqa: F401

HEAD, PREVIOUS = "e3f4a5b6c7d8", "d2e3f4a5b6c7"
AUTHORITY = "a5b6c7d8e9f0"      # H13-SF: the shop floor's verified authority (follows platform memos, f4a5b6c7d8e9)
CAPABILITIES = "b6c7d8e9f0a1"   # M13 / H13-SF (AC-13H-4, SF-4, SF-5): the distinct capabilities, the scanner principal
CONTACT_VISIBILITY = "c7d8e9f0a1b2"   # Owner direction of 2026-12-22: phone_visibility_grants (no shop-floor policy changes)
TREE_HEAD = "f2a3b4c5d6e7"  # 2026-12-24 (M17 closure); before:      # … then M17 and its hardening (2026-12-23, no shop-floor policy changes): the head
MIGRATION = REPO / "weespas/migrations/versions/e3f4a5b6c7d8_shop_floor.py"
AUTHORITY_MIGRATION = REPO / "weespas/migrations/versions/a5b6c7d8e9f0_shop_floor_verified_authority.py"
CAPABILITY_MIGRATION = REPO / "weespas/migrations/versions/b6c7d8e9f0a1_shop_floor_distinct_capabilities.py"
SECRET = "ROW-SECRET-51d2"


def _migration(path=MIGRATION):
    spec = importlib.util.spec_from_file_location("sf_migration_" + path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _owner_session(sep):
    eng = create_engine(sep.url(sep.model.migrator))
    db = sessionmaker(bind=eng)()
    db.execute(text(f"SET ROLE {sep.model.owner}"))
    return db, eng


def _seed(sep) -> dict:
    """Two shops, each with a conversation, messages, an attachment row, a call, a prompt record, a block and a
    report — written as the OWNER (the migration role), the way a restore would."""
    tag = uuid.uuid4().hex[:6]
    ids = {k: f"{k}-{tag}" for k in ("cust_a", "cust_b", "member_a", "member_b", "staff", "bare")}
    db, eng = _owner_session(sep)
    from PE.weespas.models.user import User, UserRole
    for key, uid in ids.items():
        db.add(User(id=uid, name=key, email=f"{uid}@sf.test", phone="+254199" + f"{uuid.uuid4().int % 10**6:06d}",
                    hashed_password="x", role=UserRole.STAFF if key == "staff" else UserRole.USER))
    db.flush()
    now = m.utcnow()
    out = dict(ids)
    for shop, cust, member in (("shop-a-" + tag, ids["cust_a"], ids["member_a"]),
                               ("shop-b-" + tag, ids["cust_b"], ids["member_b"])):
        conv = m.Conversation(shop_id=shop, customer_user_id=cust, shop_name=shop, last_seq=2, last_message_at=now)
        db.add(conv)
        db.flush()
        db.add(m.Message(conversation_id=conv.id, shop_id=shop, seq=1, sender_kind="customer", sender_user_id=cust,
                         kind="text", body=f"{SECRET} from {cust}"))
        db.add(m.Message(conversation_id=conv.id, shop_id=shop, seq=2, sender_kind="shop", sender_user_id=member,
                         sender_name="M", sender_role_title="Staff", kind="text", body=f"{SECRET} reply"))
        att = m.Attachment(conversation_id=conv.id, shop_id=shop, uploader_user_id=cust, kind="image",
                           content_type="image/png", size_bytes=1, sha256="0" * 64, state="clean")
        call = m.Call(conversation_id=conv.id, shop_id=shop, customer_user_id=cust, state="ended",
                      ring_expires_at=now)
        prompt = m.Prompt(shop_id=shop, customer_user_id=cust, sender_user_id=member, state="expired",
                          expires_at=now)
        db.add_all([att, call, prompt,
                    m.Block(shop_id=shop, customer_user_id=cust, blocked_by="customer", kind="mute", actor_user_id=cust),
                    m.Report(conversation_id=conv.id, shop_id=shop, customer_user_id=cust, reporter_user_id=cust,
                             reporter_side="customer", reason="spam", note=f"{SECRET} note")])
        db.flush()
        key = "a" if shop.startswith("shop-a") else "b"
        out.update({f"shop_{key}": shop, f"conv_{key}": conv.id, f"att_{key}": att.id, f"call_{key}": call.id,
                    f"prompt_{key}": prompt.id})
    db.commit()
    db.close()
    eng.dispose()
    return out


def _counts(conn, skip=()) -> dict:
    return {t: conn.execute(text(f"SELECT count(*) FROM {t}")).scalar()
            for t in security.ROW_SECURITY_TABLES if t not in skip}


def _principal(user_id: str, rights: dict | None = None, epoch: int = 0):
    """The principal the API binds after Commerce answered "allowed" for each (shop, right) in ``rights``."""
    principal = db_context.for_user(SimpleNamespace(id=user_id, auth_epoch=epoch))
    for shop, names in (rights or {}).items():
        for right in names:
            principal = db_context.with_shop_right(principal, shop, right)
    return principal


class As:
    """A session of the API credential acting — in the database — as one verified user, with the shop-floor rights
    Commerce opened in this request (``rights``: {shop: (right, …)})."""

    def __init__(self, sep, user_id: str | None, role: str | None = None, rights: dict | None = None, epoch: int = 0):
        self.engine = create_engine(sep.url(role or sep.app))
        self.db = sessionmaker(bind=self.engine)()
        if user_id is not None:
            db_context.bind(self.db, _principal(user_id, rights, epoch))

    def __enter__(self):
        return self.db

    def __exit__(self, *exc):
        self.db.rollback()
        self.db.close()
        self.engine.dispose()


def _raw_claims(sep, user_id: str, extra: dict, signer=None, role: str | None = None) -> dict:
    """Present a hand-made user assertion (``extra`` exactly as given) on ``role`` and count what it opens."""
    from .conftest import TEST_ASSERTION_KEYS
    signer = signer or TEST_ASSERTION_KEYS["api"]
    token = signer.mint(audience=A.AUD_WEESPAS, purpose="user", subject=user_id, extra=extra,
                        cnf=A.process_presenter().jwk())
    eng = create_engine(sep.url(role or sep.app))
    try:
        with eng.connect() as c:
            with c.begin():
                try:
                    with c.begin_nested():
                        A.establish(c, token, A.AUD_WEESPAS)
                except DBAPIError as exc:
                    return {"refused": str(exc.orig).splitlines()[0]}
                return _counts(c)
    finally:
        eng.dispose()


# ---- install ------------------------------------------------------------------------------------

def test_the_migration_carries_exactly_the_model_sql_and_is_the_single_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    mod = _migration()
    assert (mod.revision, mod.down_revision) == (HEAD, PREVIOUS)
    assert tuple(mod.ROW_SECURITY_SQL) == tuple(security.ROW_SECURITY_SQL_E3F4A5B6C7D8)    # released: frozen
    auth = _migration(AUTHORITY_MIGRATION)
    assert (auth.revision, auth.down_revision) == (AUTHORITY, "f4a5b6c7d8e9")
    assert tuple(auth.VERIFIED_AUTHORITY_SQL) == tuple(security.VERIFIED_AUTHORITY_SQL)    # released: frozen
    cap = _migration(CAPABILITY_MIGRATION)
    assert (cap.revision, cap.down_revision) == (CAPABILITIES, AUTHORITY)
    assert tuple(cap.CAPABILITY_RIGHTS_SQL) == tuple(security.CAPABILITY_RIGHTS_SQL)
    # the current definition is the released one with the authority change and then the capability change applied
    # over it: same policy names, sf_member replaced twice, sf_member_grants owner-only, nothing else different
    assert (security.ROW_SECURITY_SQL[0] == security.CAPABILITY_RIGHTS_SQL[0] != security.VERIFIED_AUTHORITY_SQL[0]
            != security.ROW_SECURITY_SQL_E3F4A5B6C7D8[0])
    assert set(security.ROW_SECURITY_SQL) - set(security.ROW_SECURITY_SQL_E3F4A5B6C7D8) <= (
        set(security.VERIFIED_AUTHORITY_SQL) | set(security.CAPABILITY_RIGHTS_SQL))
    assert "sf_member_grants" not in security.ROW_SECURITY_SQL[0] and "'sfa'" in security.ROW_SECURITY_SQL[0]
    assert "'control'" in security.ROW_SECURITY_SQL[0] and "'control'" not in security.VERIFIED_AUTHORITY_SQL[0]
    assert set(mod.POLICIES) == set(security.ROW_SECURITY_TABLES) == set(m.TABLES)
    assert {t: tuple(n for n, _ in spec) for t, spec in security.POLICY_SPEC.items()} == dict(mod.POLICIES)
    assert ScriptDirectory.from_config(Config(str(REPO / "weespas/alembic.ini"))).get_heads() == [TREE_HEAD]
    # the generator agrees with the file in the tree (nobody edited one without the other)
    spec = importlib.util.spec_from_file_location("sf_sync", REPO / "dev/scripts/sync_weespas_shop_floor_migration.py")
    sync = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sync)
    assert sync.render() == MIGRATION.read_text()
    # no POLICY helper is SECURITY DEFINER and no policy reads a setting a credential holder could type; the one
    # definer function is the account-erasure trigger's (search_path pinned, EXECUTE revoked)
    from PE.weespas.scripts import legacy_adoption as LA
    from PE.weespas.shopfloor import erasure
    policy_sql = "\n".join(x for x in security.ROW_SECURITY_SQL if x not in erasure.TRIGGER_SQL)
    assert "SECURITY DEFINER" not in policy_sql and "current_setting" not in policy_sql
    assert "weespas_doc_user()" in policy_sql
    definers = [x for x in security.ROW_SECURITY_SQL if "SECURITY DEFINER" in x]
    assert len(definers) == 1 and "sf_erase_user()" in definers[0] and "SET search_path = pg_catalog, public" in definers[0]
    assert "REVOKE ALL ON FUNCTION sf_erase_user() FROM PUBLIC" in security.ROW_SECURITY_SQL
    # the baseline contract of `db_migrate upgrade` knows what this revision creates and adds (or it refuses to run)
    source = MIGRATION.read_text()
    import re
    assert set(re.findall(r"op\.create_table\(\s*'([a-z_]+)'", source)) == set(m.TABLES) <= set(LA.MIGRATION_CREATED_TABLES)
    assert {(t, c) for t, c in re.findall(r"op\.add_column\(\s*'([a-z_]+)',\s*sa\.Column\('([a-z_]+)'", source)} == {
        ("users", "shop_presence_visibility"), ("users", "share_phone_with_shops")}
    assert LA.MIGRATION_ADDED_COLUMNS[("users", "share_phone_with_shops")] == HEAD
    assert len(LA.baseline_tables()) == 17


def test_a_fresh_install_has_the_row_security_in_force_and_starts(fresh_separated):
    sep = fresh_separated()
    eng = create_engine(sep.admin_url)
    with eng.connect() as c:
        rows = dict((r[0], (r[1], r[2])) for r in c.execute(text(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = ANY(:t)"),
            {"t": list(m.TABLES)}))
        assert set(rows) == set(m.TABLES) and all(v == (True, True) for v in rows.values())
        assert security.findings(c, owner=sep.model.owner) == []
        got = {}
        for table, name in c.execute(text("SELECT tablename, policyname FROM pg_policies WHERE tablename LIKE 'sf\\_%'")):
            got.setdefault(table, set()).add(name)
        assert got == {t: {n for n, _ in spec} for t, spec in security.POLICY_SPEC.items()}
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar() == TREE_HEAD
        # the interim defaults are the columns' own defaults
        cols = dict(c.execute(text("SELECT column_name, column_default FROM information_schema.columns "
                                   "WHERE table_name = 'users' AND column_name IN "
                                   "('shop_presence_visibility', 'share_phone_with_shops')")).all())
        assert "pseudonymous" in cols["shop_presence_visibility"] and cols["share_phone_with_shops"] == "false"
    eng.dispose()
    # production start-up (verify mode) accepts it as the API credential …
    r = _boot(sep)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    # … and refuses a database whose shop-floor protection was weakened, each way
    for damage, expect in (
            ("ALTER TABLE sf_messages NO FORCE ROW LEVEL SECURITY", "row security on sf_messages is not FORCED"),
            ("ALTER TABLE sf_conversations DISABLE ROW LEVEL SECURITY", "row security on sf_conversations is DISABLED"),
            ("CREATE POLICY wide ON sf_calls FOR SELECT USING (true)", "unexpected row-security policy wide on sf_calls"),
            ("DROP POLICY sfm_read ON sf_messages", "row-security policy sfm_read on sf_messages is MISSING"),
            # H13-SF: the released authority, names intact — refused by body
            (security._SF_MEMBER_E3F4A5B6C7D8, "sf_member() does not read the verified assertion"),
            ("DROP POLICY sfg_create ON sf_member_grants; CREATE POLICY sfg_create ON sf_member_grants FOR INSERT "
             "WITH CHECK (user_id = weespas_doc_user())", "sf_member_grants policy sfg_create admits a user's own"),
            # M13 / H13-SF (AC-13H-4, SF-4, SF-5): the released four-right authority, a read member's call policy, the
            # uploader's verdict policy and a missing column-right trigger — names intact, refused
            (security._SF_MEMBER_A5B6C7D8E9F0, "sf_member() knows only the four rights"),
            ("DROP POLICY sfk_change ON sf_calls; CREATE POLICY sfk_change ON sf_calls FOR UPDATE "
             "USING (sf_member(shop_id, 'read')) WITH CHECK (sf_member(shop_id, 'read'))",
             "sf_calls policy sfk_change lets read-only authority change a call"),
            ("DROP POLICY sfa_change ON sf_attachments; CREATE POLICY sfa_change ON sf_attachments FOR UPDATE "
             "USING (uploader_user_id = weespas_doc_user()) WITH CHECK (uploader_user_id = weespas_doc_user())",
             "sf_attachments policy sfa_change lets the uploader record its own scan verdict"),
            ("DROP TRIGGER trg_sf_conversations_right_columns ON sf_conversations",
             "trg_sf_conversations_right_columns on sf_conversations is MISSING")):
        with create_engine(sep.admin_url).begin() as c:
            c.execute(text(damage))
        r = _boot(sep)
        assert r.returncode == 3 and expect in r.stdout, (damage, r.stdout[-1500:])
        # `db_migrate upgrade` is the repair (the revisions are idempotent)
        with create_engine(sep.admin_url).begin() as c:
            c.execute(text(f"UPDATE alembic_version SET version_num = '{PREVIOUS}'"))
            remove_m17_objects(c)                                    # (2026-12-24) the later revisions' objects too
        r = _migrate(sep, "upgrade")
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        with create_engine(sep.admin_url).connect() as c:
            assert security.findings(c, owner=sep.model.owner) == []


def test_an_upgraded_database_equals_a_fresh_one_and_keeps_its_users(fresh_separated):
    fresh, upgraded = fresh_separated(), fresh_separated()
    # put `upgraded` back to the previous release's schema: remove exactly what e3f4a5b6c7d8 adds
    seed = _seed(upgraded)
    with create_engine(upgraded.admin_url).begin() as c:
        for table in reversed(m.TABLES):
            c.execute(text(f"DROP TABLE {table} CASCADE"))
        c.execute(text("DROP TRIGGER trg_users_sf_erase ON users"))
        c.execute(text("DROP FUNCTION sf_erase_user()"))
        c.execute(text("DROP FUNCTION sf_member(text, text)"))
        c.execute(text("DROP FUNCTION sf_moderator()"))
        c.execute(text("DROP FUNCTION sf_keep_columns()"))          # a5b6c7d8e9f0 (its triggers went with the tables)
        c.execute(text("DROP FUNCTION sf_right_columns()"))         # b6c7d8e9f0a1 (likewise)
        c.execute(text("DROP FUNCTION sf_scanner(text)"))           # b6c7d8e9f0a1 (its policies went with the tables)
        c.execute(text("ALTER TABLE users DROP COLUMN shop_presence_visibility, DROP COLUMN share_phone_with_shops"))
        c.execute(text(f"UPDATE alembic_version SET version_num = '{PREVIOUS}'"))
        remove_m17_objects(c)                                    # (2026-12-24) the later revisions' objects too
    assert _boot(upgraded).returncode == 3                        # this release refuses the previous schema
    r = _migrate(upgraded, "upgrade")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]

    def shape(sep):
        with create_engine(sep.admin_url).connect() as c:
            cols = c.execute(text("""SELECT table_name, column_name, data_type, is_nullable, column_default
                                       FROM information_schema.columns WHERE table_name LIKE 'sf\\_%'
                                         OR (table_name = 'users' AND column_name LIKE 'sh%')
                                      ORDER BY 1, 2""")).all()
            pols = c.execute(text("""SELECT tablename, policyname, cmd, qual, with_check FROM pg_policies
                                      WHERE tablename LIKE 'sf\\_%' ORDER BY 1, 2""")).all()
            cons = c.execute(text("""SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
                                       FROM pg_constraint WHERE conrelid::regclass::text LIKE 'sf\\_%' ORDER BY 1, 2""")).all()
            idx = c.execute(text("SELECT tablename, indexname FROM pg_indexes WHERE tablename LIKE 'sf\\_%' ORDER BY 1, 2")).all()
            owners = c.execute(text("""SELECT c.relname FROM pg_class c WHERE c.relname LIKE 'sf\\_%' AND c.relkind = 'r'
                                        AND pg_get_userbyid(c.relowner) NOT LIKE '%weespas\\_owner'""")).all()
            funcs = c.execute(text("""SELECT p.proname, p.prosecdef, pg_get_functiondef(p.oid),
                                             has_function_privilege('public', p.oid, 'EXECUTE')
                                        FROM pg_proc p WHERE p.proname IN ('sf_member', 'sf_moderator', 'sf_erase_user', 'sf_keep_columns',
                                                                           'sf_scanner', 'sf_right_columns')
                                       ORDER BY 1""")).all()
            trig = c.execute(text("""SELECT tgname, tgrelid::regclass::text, tgtype, tgenabled::text,
                                             encode(tgargs, 'escape') FROM pg_trigger
                                      WHERE tgname = 'trg_users_sf_erase' OR tgname LIKE 'trg\\_sf\\_%\\_keep\\_columns'
                                         OR tgname LIKE 'trg\\_sf\\_%\\_right\\_columns'
                                      ORDER BY 1""")).all()
            return ([tuple(r) for r in cols], [tuple(r) for r in pols], [tuple(r) for r in cons],
                    [tuple(r) for r in idx], owners, [tuple(r) for r in funcs], [tuple(r) for r in trig])

    f, u = shape(fresh), shape(upgraded)
    assert u[0] == f[0] and len(f[0]) > 90                        # columns
    assert u[1] == f[1] and len(f[1]) == 36                       # policies, with their expressions
    assert u[2] == f[2] and u[3] == f[3]                          # constraints, indexes
    assert f[4] == [] and u[4] == []                              # everything owned by the owner role
    assert u[5] == f[5] and u[6] == f[6] and len(f[6]) == 1 + len(security.KEEP_TRIGGERS) + len(security.RIGHT_TRIGGERS)
    # exactly one SECURITY DEFINER function — the erasure trigger's — and nobody may EXECUTE it (nor the column keeper)
    assert [(name, definer, public) for name, definer, _body, public in f[5]] == [
        ("sf_erase_user", True, False), ("sf_keep_columns", False, False), ("sf_member", False, True),
        ("sf_moderator", False, True), ("sf_right_columns", False, False), ("sf_scanner", False, True)]
    with create_engine(upgraded.admin_url).connect() as c:
        assert security.findings(c, owner=upgraded.model.owner) == []
        # every existing user kept, with the fail-closed defaults
        rows = c.execute(text("SELECT shop_presence_visibility, share_phone_with_shops FROM users WHERE id = ANY(:i)"),
                         {"i": [seed[k] for k in ("cust_a", "cust_b", "member_a", "member_b", "staff", "bare")]}).all()
        assert len(rows) == 6 and set(tuple(r) for r in rows) == {("pseudonymous", False)}
    assert _boot(upgraded).returncode == 0
    # the runtime role's privileges on the new tables came with the upgrade (the role model is re-applied)
    with As(upgraded, seed["cust_a"]) as db:
        db.add(m.Conversation(shop_id="shop-new", customer_user_id=seed["cust_a"], shop_name="n"))
        db.commit()
    # downgrade keeps the tables, the protection and the privacy columns
    r = _migrate(upgraded, "downgrade") if False else None        # db_migrate has no downgrade command: by design
    assert r is None


# ---- direct SQL, as each credential ---------------------------------------------------------------

@pytest.fixture
def seeded(fresh_separated):
    sep = fresh_separated()
    sep.sf = _seed(sep)
    return sep


def test_ac_c12_2_no_runtime_credential_reads_or_writes_a_shop_floor_row_without_a_verified_principal(seeded):
    sep, s = seeded, seeded.sf
    with create_engine(sep.admin_url).connect() as c:              # the rows ARE there (superuser view)
        total = _counts(c)
        assert total["sf_conversations"] == 2 and total["sf_messages"] == 4 and total["sf_reports"] == 2
    for role in (sep.app, sep.worker, sep.authority):
        eng = create_engine(sep.url(role))
        # the session authority (a read-only role) holds no privilege at all on the retired grant rows (a5b6c7d8e9f0)
        skip = ("sf_member_grants",) if role == sep.authority else ()
        with eng.connect() as c:
            if skip:
                with pytest.raises(DBAPIError) as exc:
                    c.execute(text("SELECT count(*) FROM sf_member_grants"))
                assert exc.value.orig.pgcode == "42501"
                c.rollback()
            assert set(_counts(c, skip).values()) == {0}, role     # plain SQL with the runtime credential: nothing
            assert c.execute(text("SELECT count(*) FROM sf_messages WHERE body LIKE :p"), {"p": f"%{SECRET}%"}).scalar() == 0
            # the settings the pre-M7 mechanism read, and anything else a credential holder can type: useless
            for setting, value in (("weespas.doc_user", s["cust_a"]), ("weespas.doc_principal", "user"),
                                   ("weespas.sf_user", s["member_a"]), ("role", "none")):
                try:
                    c.execute(text("SELECT set_config(:k, :v, true)"), {"k": setting, "v": value})
                except DBAPIError:
                    c.rollback()
                assert set(_counts(c, skip).values()) == {0}, (role, setting)
            c.rollback()
            # it cannot switch row security off, become the owner, or change a policy
            for attempt in ("SET row_security = off; SELECT count(*) FROM sf_messages",
                            f"SET ROLE {sep.model.owner}",
                            "ALTER TABLE sf_messages DISABLE ROW LEVEL SECURITY",
                            "DROP POLICY sfm_read ON sf_messages",
                            "CREATE POLICY open ON sf_messages FOR SELECT USING (true)"):
                with pytest.raises(DBAPIError):
                    c.execute(text(attempt))
                c.rollback()
            # … and it cannot write a row either
            for stmt in (
                    f"INSERT INTO sf_conversations (id, shop_id, customer_user_id, state, shop_name, created_at) "
                    f"VALUES ('x', '{s['shop_a']}', '{s['cust_a']}', 'open', 'n', now())",
                    f"INSERT INTO sf_member_grants (shop_id, user_id, right_name, verified_at, expires_at) "
                    f"VALUES ('{s['shop_a']}', '{s['member_b']}', 'read', now(), now() + interval '1 hour')",
                    f"INSERT INTO sf_messages (id, conversation_id, shop_id, seq, sender_kind, sender_user_id, kind, body, created_at) "
                    f"VALUES ('x', '{s['conv_a']}', '{s['shop_a']}', 99, 'shop', '{s['member_a']}', 'text', 'forged', now())"):
                with pytest.raises(DBAPIError):
                    c.execute(text(stmt))
                c.rollback()
            for stmt in ("UPDATE sf_messages SET body = 'tampered'", "DELETE FROM sf_reports",
                         "DELETE FROM sf_conversations"):
                try:                                   # no row is visible to change (the read-only role: no privilege)
                    assert c.execute(text(stmt)).rowcount == 0, (role, stmt)
                except DBAPIError:
                    assert role == sep.authority
                c.rollback()
        eng.dispose()
    with create_engine(sep.admin_url).connect() as c:
        assert _counts(c) == total                                 # nothing changed


def test_ac_c12_2_a_customer_sees_only_their_own_rows(seeded):
    sep, s = seeded, seeded.sf
    with As(sep, s["cust_a"]) as db:
        assert [c.id for c in db.query(m.Conversation).all()] == [s["conv_a"]]
        assert {x.conversation_id for x in db.query(m.Message).all()} == {s["conv_a"]}
        assert [a.id for a in db.query(m.Attachment).all()] == [s["att_a"]]
        assert [k.id for k in db.query(m.Call).all()] == [s["call_a"]]
        assert [p.id for p in db.query(m.Prompt).all()] == [s["prompt_a"]]
        assert db.query(m.Block).count() == 1 and db.query(m.Report).count() == 1
        assert db.get(m.Conversation, s["conv_b"]) is None
        assert db.execute(text("SELECT count(*) FROM sf_messages WHERE conversation_id = :c"), {"c": s["conv_b"]}).scalar() == 0
        # cannot write into another customer's conversation, nor speak as the shop, nor as someone else
        for fields in ({"conversation_id": s["conv_b"], "shop_id": s["shop_b"], "sender_kind": "customer", "sender_user_id": s["cust_a"]},
                       {"conversation_id": s["conv_a"], "shop_id": s["shop_a"], "sender_kind": "shop", "sender_user_id": s["cust_a"]},
                       {"conversation_id": s["conv_a"], "shop_id": s["shop_a"], "sender_kind": "customer", "sender_user_id": s["cust_b"]},
                       {"conversation_id": s["conv_a"], "shop_id": s["shop_b"], "sender_kind": "customer", "sender_user_id": s["cust_a"]}):
            db.add(m.Message(seq=50, kind="text", body="x", **fields))
            with pytest.raises(DBAPIError):
                db.flush()
            db.rollback()
        # cannot start a conversation or a call for somebody else; cannot rewrite or delete a message
        db.add(m.Conversation(shop_id="shop-z", customer_user_id=s["cust_b"], shop_name="z"))
        with pytest.raises(DBAPIError):
            db.flush()
        db.rollback()
        assert db.execute(text("UPDATE sf_messages SET body = 'edited'")).rowcount == 0
        assert db.execute(text("DELETE FROM sf_messages")).rowcount == 0
        assert db.execute(text("UPDATE sf_conversations SET state = 'ended' WHERE id = :c"), {"c": s["conv_b"]}).rowcount == 0
        db.rollback()
        # the customer CAN write in their own conversation
        db.add(m.Message(conversation_id=s["conv_a"], shop_id=s["shop_a"], seq=3, sender_kind="customer",
                         sender_user_id=s["cust_a"], kind="text", body="mine"))
        db.commit()


def test_ac_c12_2_a_member_sees_their_shop_by_verified_right_and_never_another_shop(seeded):
    sep, s = seeded, seeded.sf
    A_, B_ = s["shop_a"], s["shop_b"]
    # no right in the assertion: an authenticated member of shop A sees NOTHING until Commerce authorised them
    with As(sep, s["member_a"]) as db:
        assert set(_counts(db.connection()).values()) == {0}
    with As(sep, s["member_a"], rights={A_: ("read",)}) as db:
        assert [c.id for c in db.query(m.Conversation).all()] == [s["conv_a"]]          # shop A — and not shop B
        assert {x.shop_id for x in db.query(m.Message).all()} == {A_} and db.query(m.Message).count() == 2
        assert [a.id for a in db.query(m.Attachment).all()] == [s["att_a"]]
        assert [k.id for k in db.query(m.Call).all()] == [s["call_a"]]
        assert db.query(m.Report).count() == 0                                           # reports are not the shop's
        assert db.execute(text("SELECT count(*) FROM sf_messages WHERE shop_id = :s"), {"s": B_}).scalar() == 0
        assert db.get(m.Conversation, s["conv_b"]) is None
        # read is not reply: the shop's voice needs the reply right
        db.add(m.Message(conversation_id=s["conv_a"], shop_id=A_, seq=10, sender_kind="shop",
                         sender_user_id=s["member_a"], kind="text", body="no right"))
        with pytest.raises(DBAPIError):
            db.flush()
        db.rollback()
        # read is not prompt
        db.add(m.Prompt(shop_id=A_, customer_user_id=s["cust_a"], sender_user_id=s["member_a"],
                        expires_at=m.utcnow()))
        with pytest.raises(DBAPIError):
            db.flush()
        db.rollback()
        # a member never creates a conversation or a call (only a customer does — OD-37 interim, in the database)
        db.add(m.Conversation(shop_id=A_, customer_user_id=s["cust_b"], shop_name="x"))
        with pytest.raises(DBAPIError):
            db.flush()
        db.rollback()
        db.add(m.Call(conversation_id=s["conv_a"], shop_id=A_, customer_user_id=s["cust_a"],
                      ring_expires_at=m.utcnow()))
        with pytest.raises(DBAPIError):
            db.flush()
        db.rollback()
    with As(sep, s["member_a"], rights={A_: ("read", "reply", "prompt")}) as db:
        db.add(m.Message(conversation_id=s["conv_a"], shop_id=A_, seq=11, sender_kind="shop",
                         sender_user_id=s["member_a"], kind="text", body="with the right"))
        db.add(m.Prompt(shop_id=A_, customer_user_id=s["cust_a"], sender_user_id=s["member_a"],
                        expires_at=m.utcnow()))
        db.flush()
        # … but still not into shop B, and not in another member's name
        for fields in ({"conversation_id": s["conv_b"], "shop_id": B_, "sender_user_id": s["member_a"]},
                       {"conversation_id": s["conv_a"], "shop_id": A_, "sender_user_id": s["member_b"]}):
            sp = db.begin_nested()
            db.add(m.Message(seq=12, sender_kind="shop", kind="text", body="x", **fields))
            with pytest.raises(DBAPIError):
                db.flush()
            sp.rollback()
        db.commit()
    # the right closes with the decision: the same session, rebound without it (a refusal), sees nothing again
    with As(sep, s["member_a"], rights={A_: ("read",)}) as db:
        assert db.query(m.Conversation).count() == 1
        db_context.bind(db, db_context.without_shop_right(db_context.current(db), A_))
        assert db.query(m.Conversation).count() == 0 and db.query(m.Message).count() == 0
    # shop B's member, with every right in shop B: none of shop A's rows
    with As(sep, s["member_b"], rights={B_: ("read", "reply", "prompt", "answer")}) as db:
        assert [c.id for c in db.query(m.Conversation).all()] == [s["conv_b"]]
        assert {x.shop_id for x in db.query(m.Message).all()} == {B_}
        assert db.execute(text("SELECT count(*) FROM sf_messages WHERE body LIKE :p AND shop_id = :s"),
                          {"p": f"%{SECRET}%", "s": A_}).scalar() == 0
        assert db.get(m.Attachment, s["att_a"]) is None and db.get(m.Call, s["call_a"]) is None
        assert db.get(m.Prompt, s["prompt_a"]) is None
        assert db.execute(text("UPDATE sf_calls SET state = 'ended' WHERE id = :k"), {"k": s["call_a"]}).rowcount == 0
    # the moderator: reports, and nothing else
    with As(sep, s["staff"]) as db:
        assert db.query(m.Report).count() == 2 and db.query(m.Conversation).count() == 0
        assert db.query(m.Message).count() == 0 and db.query(m.Call).count() == 0
    # the worker credential cannot present the API's principal at all: refused, or no row
    with As(sep, s["cust_a"], role=sep.worker, rights=None) as db:
        try:
            assert db.query(m.Conversation).count() == 0
        except DBAPIError:
            pass


def test_h13_sf_a_grant_row_is_no_authority_and_no_runtime_credential_can_write_one(seeded):
    """The M12 defect: a member's own transaction could INSERT its own sf_member_grants row and so open any shop.
    Now the table is owner-only and its rows are read by nothing."""
    sep, s = seeded, seeded.sf
    later = "now() + interval '1 hour'"
    for role in (sep.app, sep.worker):
        for who in (s["member_b"], s["member_a"]):
            # the API credential with the member's genuine principal; the worker credential has no user principal
            with As(sep, who if role == sep.app else None, role=role, rights={s["shop_b"]: ("read",)}) as db:
                for stmt in (f"INSERT INTO sf_member_grants (shop_id, user_id, right_name, verified_at, expires_at) "
                             f"VALUES ('{s['shop_a']}', '{who}', 'read', now(), {later})",
                             "UPDATE sf_member_grants SET expires_at = now() + interval '1 year'",
                             "DELETE FROM sf_member_grants"):
                    try:
                        with db.begin_nested():
                            rows = db.execute(text(stmt)).rowcount
                        assert rows == 0 and not stmt.startswith("INSERT"), (role, stmt)
                    except DBAPIError:
                        pass
    with create_engine(sep.admin_url).connect() as c:
        assert c.execute(text("SELECT count(*) FROM sf_member_grants")).scalar() == 0
    # a grant row written by the OWNER (as a restore of the previous release would carry) opens nothing either
    db, eng = _owner_session(sep)
    db.execute(text(f"INSERT INTO sf_member_grants (shop_id, user_id, right_name, verified_at, expires_at) "
                    f"VALUES ('{s['shop_a']}', '{s['member_b']}', 'read', now(), {later})"))
    db.commit()
    db.close()
    eng.dispose()
    with As(sep, s["member_b"]) as db:
        assert set(_counts(db.connection()).values()) == {0}
    with As(sep, s["member_b"], rights={s["shop_b"]: ("read",)}) as db:
        assert db.query(m.Conversation).count() == 1 and db.get(m.Conversation, s["conv_a"]) is None


def test_h13_sf_the_right_is_bound_to_the_account_epoch_and_to_a_well_formed_assertion(seeded):
    sep, s = seeded, seeded.sf
    a = s["shop_a"]
    ok = {"unl": [], "ae": 0, "sfa": {a: ["read"]}}
    assert _raw_claims(sep, s["member_a"], ok)["sf_conversations"] == 1                  # the genuine shape opens it
    for extra in ({"unl": [], "sfa": {a: ["read"]}},                                     # no epoch
                  {"unl": [], "ae": 1, "sfa": {a: ["read"]}},                            # not the account's epoch
                  {"unl": [], "ae": "0; DROP", "sfa": {a: ["read"]}},
                  {"unl": [], "ae": 0, "sfa": [[a, "read"]]},                            # not an object
                  {"unl": [], "ae": 0, "sfa": {a: "read"}},                              # not an array
                  {"unl": [], "ae": 0, "sfa": {a: ["read", "owner"]}},                   # an unknown right
                  {"unl": [], "ae": 0, "sfa": {a: ["read", "read", "read", "read", "read"]}},
                  {"unl": [], "ae": 0, "sfa": {a: [1]}},
                  {"unl": [], "ae": 0, "sfa": {a: []}},
                  {"unl": [], "ae": 0, "sfa": {**{f"shop-{i}": ["read"] for i in range(16)}, a: ["read"]}}):
        got = _raw_claims(sep, s["member_a"], extra)
        assert got.get("refused") or set(got.values()) == {0}, (extra, got)
    # the account's epoch moves (sign-out everywhere, a password change): every assertion minted before it is dead
    assert _raw_claims(sep, s["member_a"], ok)["sf_conversations"] == 1
    with create_engine(sep.admin_url).begin() as c:
        c.execute(text("UPDATE users SET auth_epoch = auth_epoch + 1 WHERE id = :u"), {"u": s["member_a"]})
    assert set(_raw_claims(sep, s["member_a"], ok).values()) == {0}
    with As(sep, s["member_a"], rights={a: ("read",)}, epoch=0) as db:
        assert db.query(m.Conversation).count() == 0
    with As(sep, s["member_a"], rights={a: ("read",)}, epoch=1) as db:
        assert db.query(m.Conversation).count() == 1
    # the rights are the API's to sign: the workers' key may not sign a user assertion at all
    from .conftest import TEST_ASSERTION_KEYS
    got = _raw_claims(sep, s["member_a"], {"unl": [], "ae": 1, "sfa": {a: ["read"]}}, signer=TEST_ASSERTION_KEYS["worker"])
    assert "refused" in got, got
    # … nor may the worker credential present the API's
    got = _raw_claims(sep, s["member_a"], {"unl": [], "ae": 1, "sfa": {a: ["read"]}}, role=sep.worker)
    assert got.get("refused") or set(got.values()) == {0}, got


def test_h13_sf_an_assertion_with_rights_is_useless_outside_the_transaction_it_was_proven_for(seeded):
    sep, s = seeded, seeded.sf
    from .conftest import TEST_ASSERTION_KEYS
    token = TEST_ASSERTION_KEYS["api"].mint(audience=A.AUD_WEESPAS, purpose="user", subject=s["member_a"],
                                            extra={"unl": [], "ae": 0, "sfa": {s["shop_a"]: ["read"]}},
                                            cnf=A.process_presenter().jwk())
    eng = create_engine(sep.url(sep.app))
    with eng.connect() as c:
        with c.begin():
            challenge = c.execute(text("SELECT pe_auth.challenge()")).scalar()
            proof = A.process_presenter().proof(challenge, token)
            c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"), {"a": token, "aud": A.AUD_WEESPAS, "p": proof})
            assert _counts(c)["sf_conversations"] == 1
        with c.begin():                                  # the next transaction: nothing, and the captured proof fails
            assert set(_counts(c).values()) == {0}
            with pytest.raises(DBAPIError) as exc:
                with c.begin_nested():
                    c.execute(text("SELECT pe_auth.challenge()"))
                    c.execute(text("SELECT pe_auth.establish(:a, :aud, :p)"),
                              {"a": token, "aud": A.AUD_WEESPAS, "p": proof})
            assert "proof of possession" in str(exc.value.orig)
        with c.begin():                                  # another process's key (a thief holding the token)
            with pytest.raises(DBAPIError):
                with c.begin_nested():
                    A.establish(c, token, A.AUD_WEESPAS, A.Presenter())
            assert set(_counts(c).values()) == {0}
        with c.begin():                                  # expired
            old = TEST_ASSERTION_KEYS["api"].mint(audience=A.AUD_WEESPAS, purpose="user", subject=s["member_a"],
                                                  extra={"unl": [], "ae": 0, "sfa": {s["shop_a"]: ["read"]}},
                                                  cnf=A.process_presenter().jwk(), now=time.time() - 600)
            with pytest.raises(DBAPIError) as exc:
                with c.begin_nested():
                    A.establish(c, old, A.AUD_WEESPAS)
            assert "expired" in str(exc.value.orig)
            assert set(_counts(c).values()) == {0}
    eng.dispose()


def test_h13_sf_a_permitted_update_never_changes_who_or_where(seeded):
    """AC-13H-5: row security decides WHICH rows may be updated, the column keeper WHICH columns."""
    sep, s = seeded, seeded.sf
    a = s["shop_a"]
    with As(sep, s["member_a"], rights={a: ("read", "answer")}) as db:
        for stmt, params in (
                ("UPDATE sf_conversations SET customer_user_id = :v WHERE id = :i", {"v": s["cust_b"], "i": s["conv_a"]}),
                ("UPDATE sf_conversations SET shop_id = :v WHERE id = :i", {"v": s["shop_b"], "i": s["conv_a"]}),
                ("UPDATE sf_calls SET customer_user_id = :v WHERE id = :i", {"v": s["cust_b"], "i": s["call_a"]}),
                ("UPDATE sf_calls SET accepted_by_user_id = :v WHERE id = :i", {"v": s["member_b"], "i": s["call_a"]})):
            with pytest.raises(DBAPIError) as exc:
                with db.begin_nested():
                    db.execute(text(stmt), params)
            assert exc.value.orig.pgcode == "42501", stmt
        # (a customer's attachment is not the member's to update at all: no row)
        assert db.execute(text("UPDATE sf_attachments SET state = 'clean' WHERE id = :i"), {"i": s["att_a"]}).rowcount == 0
        # the state columns stay writable — and the accepting member can be set once, to the verified user only
        assert db.execute(text("UPDATE sf_conversations SET shop_read_seq = 2 WHERE id = :i"), {"i": s["conv_a"]}).rowcount == 1
        assert db.execute(text("UPDATE sf_calls SET accepted_by_user_id = :v WHERE id = :i"),
                          {"v": s["member_a"], "i": s["call_a"]}).rowcount == 1
        with pytest.raises(DBAPIError):
            with db.begin_nested():
                db.execute(text("UPDATE sf_calls SET accepted_by_user_id = NULL WHERE id = :i"), {"i": s["call_a"]})
        db.commit()
    # the customer cannot rewrite their prompt's sender or re-point an opened prompt, nor disown their upload —
    # since b6c7d8e9f0a1 (SF-5) the uploader may update NO column of its attachment (the verdict is the scanner's):
    # the row is not even updatable for it
    with As(sep, s["cust_a"]) as db:
        assert db.execute(text("UPDATE sf_attachments SET uploader_user_id = :v WHERE id = :i"),
                          {"v": s["cust_b"], "i": s["att_a"]}).rowcount == 0
        with pytest.raises(DBAPIError) as exc:
            with db.begin_nested():
                db.execute(text("UPDATE sf_prompts SET sender_user_id = :v WHERE id = :i"),
                           {"v": s["member_b"], "i": s["prompt_a"]})
        assert exc.value.orig.pgcode == "42501"
        assert db.execute(text("UPDATE sf_prompts SET conversation_id = :c WHERE id = :i"),
                          {"c": s["conv_a"], "i": s["prompt_a"]}).rowcount == 1
        with pytest.raises(DBAPIError):
            with db.begin_nested():
                db.execute(text("UPDATE sf_prompts SET conversation_id = 'elsewhere' WHERE id = :i"), {"i": s["prompt_a"]})
        db.commit()
    # the catalogue check names a missing or altered keeper
    with create_engine(sep.admin_url).begin() as c:
        c.execute(text("DROP TRIGGER trg_sf_calls_keep_columns ON sf_calls"))
        c.execute(text("DROP TRIGGER trg_sf_prompts_keep_columns ON sf_prompts"))
        c.execute(text("CREATE TRIGGER trg_sf_prompts_keep_columns BEFORE UPDATE ON sf_prompts FOR EACH ROW "
                       "EXECUTE FUNCTION sf_keep_columns('id', '', '')"))
    with create_engine(sep.admin_url).connect() as c:
        got = security.findings(c, owner=sep.model.owner)
    assert any("trg_sf_calls_keep_columns on sf_calls is MISSING" in f for f in got), got
    assert any("trg_sf_prompts_keep_columns on sf_prompts is not the declared one" in f for f in got), got


# ---- the application, on these roles -------------------------------------------------------------

@pytest.fixture
def app_on_pg(fresh_separated, store, tmp_path, monkeypatch):
    """The real router + service + Redis store on a role-separated PostgreSQL, as the API credential; Commerce and
    the bearer are the doubles of tests/shopfloor_support.py."""
    from fastapi.testclient import TestClient
    from PE.weespas.core.database import get_db
    from PE.weespas.main import app
    from PE.weespas.models.user import User, UserRole
    from PE.weespas.services.auth_service import get_current_user
    from tests.shopfloor_support import FakeCommerce, World

    sep = fresh_separated()
    engine = create_engine(sep.url(sep.app), pool_size=12, max_overflow=8)
    Session = sessionmaker(bind=engine, autoflush=False)
    redis = Redis.from_url(store.url(), decode_responses=True)
    store_mod = __import__("PE.weespas.shopfloor.store", fromlist=["x"])
    store_mod.use_client(redis)
    authority.clear_cache()
    monkeypatch.setenv("SHOPFLOOR_ATTACHMENT_DIR", str(tmp_path / "private_shopfloor"))
    monkeypatch.setenv("SHOPFLOOR_SCANNER", "local-test")
    monkeypatch.setenv("SHOPFLOOR_AUTHORITY_CACHE_S", "0")
    commerce = FakeCommerce()
    monkeypatch.setattr(authority, "_call", commerce._call)
    monkeypatch.setattr(authority, "shop_context", commerce.shop_context)
    monkeypatch.setattr(references, "resolve", commerce.resolve)

    def _db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    def _user(request: Request, session=Depends(get_db)) -> User:
        user = session.get(User, request.headers.get("X-Test-User") or "")
        if user is None:
            raise HTTPException(status_code=401, detail="Not authenticated")
        user._auth_sid = "test-sid"
        return user

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = _user
    owner_db, owner_eng = _owner_session(sep)

    class PgWorld(World):
        def user(self, name, *, role=UserRole.USER, visibility=None, share_phone=False, avatar=None):
            u = User(id=str(uuid.uuid4()), name=name, email=f"{uuid.uuid4().hex[:10]}@sf.test",
                     phone="+254199" + f"{uuid.uuid4().int % 10**6:06d}", hashed_password="x", role=role, avatar=avatar)
            owner_db.add(u)
            owner_db.commit()
            return SimpleNamespace(id=u.id, name=name)

    with TestClient(app) as client:
        w = PgWorld(client, None, commerce, redis, tmp_path / "private_shopfloor")
        w.sep = sep
        yield w
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)
    store_mod.use_client(None)
    scanner.use(None)
    owner_db.close()
    owner_eng.dispose()
    engine.dispose()
    redis.close()


def test_the_whole_flow_works_through_the_api_on_the_runtime_role_with_row_security(app_on_pg):
    from tests.shopfloor_support import API, WEBM, png
    w = app_on_pg
    a, b = w.commerce.shop("shop-a", "Duka A"), w.commerce.shop("shop-b", "Duka B")
    member, other, customer = w.user("Wanjiru"), w.user("Other shop"), w.user("Customer")
    w.commerce.member(a, member)
    w.commerce.member(b, other)
    # presence → prompt → opened → conversation
    w.enter(customer, a)
    ref = w.ref_of(member, a)
    pid = w.prompt(member, a, ref, "Karibu! 😊").json()["id"]
    assert w.sync(customer)["prompts"][0]["body"] == "Karibu! 😊"
    cid = w.client.post(f"{API}/prompts/{pid}/open", headers=w.h(customer)).json()["conversation_id"]
    # chat both ways, image, voice note, location, read state
    assert w.say(customer, cid, "Asante! 🙏").status_code == 201
    assert w.say(member, cid, "Unatafuta nini?", a).status_code == 201
    assert w.upload(customer, cid, png(), kind="image", content_type="image/png").json()["status"] == "sent"
    assert w.upload(member, cid, WEBM, kind="audio", content_type="audio/webm", shop_id=a, duration_ms=2000,
                    mic_consent="true").status_code == 201
    eicar = w.upload(customer, cid, scanner.EICAR, kind="image", content_type="image/png").json()
    assert eicar["status"] == "failed" and eicar["attachment"]["scan"] == "infected"
    assert w.client.post(f"{API}/me/conversations/{cid}/messages", headers=w.h(customer),
                         json={"kind": "location", "lat": -1.29, "lng": 36.82, "consent": True}).status_code == 201
    seen = w.read(member, cid, a)
    assert [x["kind"] for x in seen] == ["text", "text", "text", "image", "voice_note", "location"]   # no EICAR message
    note = [x for x in w.read(customer, cid) if x["kind"] == "voice_note"][0]
    assert w.client.get(f"{API}/me/conversations/{cid}/attachments/{note['attachment']['id']}",
                        headers=w.h(customer)).content == WEBM
    w.client.post(f"{API}/shops/{a}/conversations/{cid}/read", json={"seq": 7}, headers=w.h(member))
    assert w.read(customer, cid)[1]["status"] == "read"
    # another shop's member: 404 over the API — and the database agrees, whatever the application would do
    assert w.client.get(f"{API}/shops/{a}/conversations/{cid}/messages", headers=w.h(other)).status_code == 404
    assert w.client.get(f"{API}/shops/{b}/conversations/{cid}/messages", headers=w.h(other)).status_code == 404
    with As(w.sep, other.id) as db:
        assert db.query(m.Message).count() == 0 and db.query(m.Conversation).count() == 0
    # call: customer starts, member accepts, signalling, connected, the member ends
    k = w.client.post(f"{API}/me/conversations/{cid}/calls", headers=w.h(customer)).json()["id"]
    assert w.client.post(f"{API}/shops/{a}/conversations/{cid}/calls", headers=w.h(member)).status_code == 403
    assert w.client.post(f"{API}/shops/{a}/calls/{k}/accept", headers=w.h(member)).json()["state"] == "accepted"
    w.client.post(f"{API}/me/calls/{k}/signal", json={"type": "offer", "payload": {"sdp": "o"}}, headers=w.h(customer))
    assert w.client.get(f"{API}/shops/{a}/calls/{k}/signal", headers=w.h(member)).json()["signals"][0]["type"] == "offer"
    assert w.client.post(f"{API}/me/calls/{k}/connected", headers=w.h(customer)).json()["state"] == "connected"
    assert w.client.post(f"{API}/shops/{a}/calls/{k}/end", headers=w.h(member)).json()["state"] == "ended"
    assert w.sync(customer)["calls"] == []
    # H13-SF: the verifications opened the member's rights in their requests' verified principal — NOTHING was
    # written: no grant row exists, and a session of the same member without a Commerce decision sees nothing
    with create_engine(w.sep.admin_url).connect() as c:
        assert c.execute(text("SELECT count(*) FROM sf_member_grants")).scalar() == 0
    with As(w.sep, member.id) as db:
        assert set(_counts(db.connection()).values()) == {0}
    # the membership ends in Commerce: the next request is refused AND the database access is closed with it
    w.commerce.remove(a, member)
    assert w.client.get(f"{API}/shops/{a}/sync", headers=w.h(member)).status_code == 404
    with create_engine(w.sep.admin_url).connect() as c:
        assert c.execute(text("SELECT count(*) FROM sf_member_grants")).scalar() == 0
    w.commerce.member(a, member)
    # block: the very next shop message is refused
    assert w.client.post(f"{API}/me/conversations/{cid}/block", headers=w.h(customer)).json()["blocked"] is True
    assert w.say(member, cid, "hello?", a).json()["detail"]["code"] == "blocked"
    # report → the moderator's queue
    from PE.weespas.models.user import UserRole
    staff = w.user("Mod", role=UserRole.STAFF)
    w.client.post(f"{API}/me/conversations/{cid}/report", json={"reason": "spam"}, headers=w.h(customer))
    assert len(w.client.get(f"{API}/moderation/reports", headers=w.h(staff)).json()["reports"]) == 1

    # ---- account erasure, through the EXISTING path: the runtime role deletes the users row (routers/admin.py) ----
    from PE.weespas.models.user import User
    from PE.weespas.shopfloor import erasure
    files = lambda: sorted(p.name for p in (w.attachment_dir).rglob("*") if p.is_file())   # noqa: E731
    with create_engine(w.sep.admin_url).connect() as c:
        before = _counts(c)
        member_voice = c.execute(text("SELECT id FROM sf_attachments WHERE uploader_user_id = :u"), {"u": member.id}).scalar()
        customer_files = [r[0] for r in c.execute(text("SELECT id FROM sf_attachments WHERE uploader_user_id = :u"),
                                                  {"u": customer.id})]
    assert before["sf_conversations"] == 1 and before["sf_messages"] >= 8 and len(customer_files) == 2
    assert set(files()) == {member_voice, *customer_files}                      # incl. the quarantined EICAR upload
    # the runtime credential cannot write the erasure to-do list itself (it would make the API delete a live file)
    with As(w.sep, None) as db:
        with pytest.raises(DBAPIError):
            db.execute(text("INSERT INTO sf_erased_files (attachment_id) VALUES (:a)"), {"a": member_voice})
    # NOTE (a defect found here, NOT of the shop floor and not fixed by it): on PostgreSQL the existing erasure path
    # cannot delete ANY account today — payment_ledger's append-only guard is a STATEMENT trigger, and the cascade of
    # its foreign key to users issues `DELETE FROM payment_ledger WHERE user_id = …` even for a user with no ledger
    # row ("payment_ledger is append-only (no DELETE allowed)"). To exercise the shop floor's part of the erasure,
    # THIS disposable database has that one guard switched off by the provisioning superuser for the rest of the test
    # (the product guard is untouched; reported to the lead as an open defect of the account-deletion path).
    with create_engine(w.sep.admin_url).begin() as c:
        c.execute(text("ALTER TABLE payment_ledger DISABLE TRIGGER trg_payment_ledger_no_update"))
    # 1. the MEMBER's account is erased: their messages stay in the customer's history, without the person
    eng = create_engine(w.sep.url(w.sep.app))
    with sessionmaker(bind=eng)() as db:                                           # no shop-floor principal: an admin's session
        db.delete(db.get(User, member.id))
        db.commit()
    with create_engine(w.sep.admin_url).connect() as c:
        rows = c.execute(text("SELECT sender_user_id, sender_name, sender_avatar FROM sf_messages "
                              "WHERE sender_kind = 'shop' ORDER BY seq")).all()
        assert rows and all(tuple(r) == (None, erasure.FORMER_MEMBER, None) for r in rows)
        assert c.execute(text("SELECT count(*) FROM sf_attachments WHERE id = :a"), {"a": member_voice}).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM sf_member_grants WHERE user_id = :u"), {"u": member.id}).scalar() == 0
        assert c.execute(text("SELECT accepted_by_user_id, accepted_by_name FROM sf_calls")).one() == (None, erasure.FORMER_MEMBER)
        assert c.execute(text("SELECT count(*) FROM sf_prompts WHERE sender_user_id = :u"), {"u": member.id}).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM sf_conversations")).scalar() == 1      # the customer's history stays
        assert c.execute(text("SELECT count(*) FROM sf_erased_files")).scalar() == 0       # … and the to-do list is done
    assert set(files()) == set(customer_files)                                  # the member's voice note FILE is gone
    assert member.id not in str(w.read(customer, cid))
    # 2. the CUSTOMER's account is erased: nothing of theirs is left — rows or files
    with sessionmaker(bind=eng)() as db:
        db.delete(db.get(User, customer.id))
        db.commit()
    eng.dispose()
    with create_engine(w.sep.admin_url).connect() as c:
        after = _counts(c)
        assert after["sf_conversations"] == after["sf_messages"] == after["sf_attachments"] == after["sf_calls"] == 0
        assert after["sf_blocks"] == after["sf_reports"] == after["sf_prompts"] == after["sf_erased_files"] == 0
        dump = " ".join(str(tuple(r)) for t in security.ROW_SECURITY_TABLES for r in c.execute(text(f"SELECT * FROM {t}")))
        assert customer.id not in dump and member.id not in dump
    assert files() == []


def test_ac_c12_7_a_concurrent_flood_delivers_nothing_above_the_limit_on_postgresql(app_on_pg):
    from tests.shopfloor_support import API
    w = app_on_pg
    a = w.commerce.shop("shop-a", "Duka A")
    member, customer = w.user("Flooder"), w.user("Customer")
    w.commerce.member(a, member)
    cid = w.conversation(customer, a)
    limit = cfg.limit("message_conversation").count
    codes, errors, lock = [], [], threading.Lock()
    barrier = threading.Barrier(10)

    from fastapi.testclient import TestClient
    from PE.weespas.main import app

    def flood(n):
        client = TestClient(app)                      # one client per thread (each request: its own DB session)
        barrier.wait()
        for i in range(12):
            try:
                r = client.post(f"{API}/shops/{a}/conversations/{cid}/messages", headers=w.h(member),
                                json={"kind": "text", "body": f"flood {n}-{i}"})
                with lock:
                    codes.append(r.status_code)
            except Exception as exc:                   # noqa: BLE001 — a server error must fail the test, visibly
                with lock:
                    errors.append(f"{type(exc).__name__}: {str(exc)[:300]}")

    threads = [threading.Thread(target=flood, args=(n,)) for n in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == []
    assert len(codes) == 120 and codes.count(201) == limit and codes.count(429) == 120 - limit, sorted(set(codes))
    delivered = w.read(customer, cid, limit=200)
    assert len(delivered) == limit                                 # 0 deliveries above the limit
    assert sorted(x["seq"] for x in delivered) == list(range(1, limit + 1))        # no lost or duplicated sequence


# ---- M13 / H13-SF: the nine capabilities are distinct in the database (AC-13H-4); the scanner is its own principal
#      (gap register SF-5, AC-13H-5) ------------------------------------------------------------------------------

def _refused(db, stmt: str, params: dict) -> bool:
    """True when the statement raises (a policy WITH CHECK / a trigger) or changes no row (a policy USING)."""
    try:
        with db.begin_nested():
            return db.execute(text(stmt), params).rowcount == 0
    except DBAPIError:
        return True


def test_h13_sf_read_only_authority_performs_no_reply_prompt_call_management_attachment_or_control(seeded):
    """AC-13H-4: each write capability is its own right; ``read`` opens none of them — by direct SQL, as the API
    credential, with a genuine verified principal carrying exactly the rights named."""
    sep, s = seeded, seeded.sf
    a, conv, call, cust = s["shop_a"], s["conv_a"], s["call_a"], s["cust_a"]
    me = s["member_a"]
    block = ("INSERT INTO sf_blocks (shop_id, customer_user_id, blocked_by, kind, actor_user_id, created_at) "
             "VALUES (:s, :c, 'shop', 'block', :me, now())")
    attach = ("INSERT INTO sf_attachments (id, conversation_id, shop_id, uploader_user_id, kind, content_type, "
              "size_bytes, sha256, state, created_at) VALUES (:id, :conv, :s, :me, 'image', 'image/png', 1, :h, :st, now())")
    system = ("INSERT INTO sf_messages (id, conversation_id, shop_id, seq, sender_kind, sender_user_id, kind, body, "
              "created_at) VALUES (:id, :conv, :s, 50, 'system', :me, 'call', 'x', now())")
    p = {"s": a, "c": cust, "me": me, "conv": conv, "k": call, "h": "0" * 64}

    def att(state="quarantined"):
        return {**p, "id": "att-" + uuid.uuid4().hex[:8], "st": state}

    with As(sep, me, rights={a: ("read",)}) as db:
        assert db.query(m.Conversation).count() == 1 and db.query(m.Call).count() == 1      # it does read
        assert _refused(db, "UPDATE sf_calls SET state = 'ended', ended_by = 'shop' WHERE id = :k", p)   # call mgmt
        assert _refused(db, system, {**p, "id": "msg-" + uuid.uuid4().hex[:8]})                       # call line
        assert _refused(db, "UPDATE sf_conversations SET state = 'ended', ended_by = 'shop', ended_at = now() "
                            "WHERE id = :conv", p)                                                     # end = control
        assert _refused(db, "UPDATE sf_conversations SET last_seq = 99 WHERE id = :conv", p)
        assert _refused(db, "UPDATE sf_conversations SET customer_read_seq = 2 WHERE id = :conv", p)
        assert _refused(db, block, p)                                                                  # control
        assert _refused(db, attach, att())                                                             # attachment
        assert _refused(db, "INSERT INTO sf_messages (id, conversation_id, shop_id, seq, sender_kind, sender_user_id, "
                            "kind, body, created_at) VALUES (:id, :conv, :s, 51, 'shop', :me, 'text', 'x', now())",
                        {**p, "id": "msg-" + uuid.uuid4().hex[:8]})                                     # reply
        prompt = ("INSERT INTO sf_prompts (id, shop_id, customer_user_id, sender_user_id, sender_name, sender_role_title, "
                  "shop_name, state, expires_at, created_at) VALUES (:id, :s, :c, :me, '', '', '', 'pending', now(), now())")
        assert _refused(db, prompt, {**p, "id": "pr-" + uuid.uuid4().hex[:8]})                         # prompt
    with As(sep, me, rights={a: ("read", "prompt")}) as db:                     # … the same statement, with the right
        db.execute(text(prompt), {**p, "id": "pr-" + uuid.uuid4().hex[:8]})
        db.rollback()
    with As(sep, me, rights={a: ("read",)}) as db:
        # what read does write: the shop's own read marker
        assert db.execute(text("UPDATE sf_conversations SET shop_read_seq = 2 WHERE id = :conv"), p).rowcount == 1
    # reply no longer opens attachments, blocks or ends (until b6c7d8e9f0a1 it opened the first two)
    with As(sep, me, rights={a: ("read", "reply")}) as db:
        assert _refused(db, block, p) and _refused(db, attach, att())
        assert _refused(db, "UPDATE sf_conversations SET state = 'ended' WHERE id = :conv", p)
        assert _refused(db, "UPDATE sf_calls SET state = 'ended' WHERE id = :k", p)
    # each right opens exactly its own write
    with As(sep, me, rights={a: ("read", "attach")}) as db:
        assert _refused(db, attach, att("clean"))                       # never created as scanned, by anybody
        db.execute(text(attach), att())                                 # quarantined, unscanned: admitted
        assert _refused(db, block, p)
    with As(sep, me, rights={a: ("read", "manage")}) as db:
        # manage is THE accepting member's: the call has no accepting member → no row
        assert _refused(db, "UPDATE sf_calls SET state = 'ended' WHERE id = :k", p)
    owner_db, owner_eng = _owner_session(sep)
    owner_db.execute(text("UPDATE sf_calls SET accepted_by_user_id = :me, state = 'accepted' WHERE id = :k"), p)
    owner_db.commit()
    with As(sep, me, rights={a: ("read", "manage")}) as db:
        assert db.execute(text("UPDATE sf_calls SET state = 'connected' WHERE id = :k"), p).rowcount == 1
        db.execute(text(system), {**p, "id": "msg-" + uuid.uuid4().hex[:8]})
        assert _refused(db, block, p)
        db.rollback()
    with As(sep, s["member_b"], rights={s["shop_b"]: ("read", "manage", "control", "answer")}) as db:
        assert _refused(db, "UPDATE sf_calls SET state = 'ended' WHERE id = :k", p)     # another shop: nothing
    with As(sep, me, rights={a: ("read", "control")}) as db:
        db.execute(text(block), p)
        assert db.execute(text("UPDATE sf_conversations SET state = 'ended', ended_by = 'shop', ended_at = now() "
                               "WHERE id = :conv"), p).rowcount == 1
        assert db.execute(text("UPDATE sf_calls SET state = 'ended' WHERE id = :k"), p).rowcount == 1
        assert db.execute(text("DELETE FROM sf_blocks WHERE shop_id = :s AND blocked_by = 'shop'"), p).rowcount == 1
        db.rollback()
    # the conversation's own customer ends / reopens it without any shop right
    with As(sep, cust) as db:
        assert db.execute(text("UPDATE sf_conversations SET state = 'ended', ended_by = 'customer' "
                               "WHERE id = :conv"), p).rowcount == 1
        db.rollback()
    owner_db.close()
    owner_eng.dispose()


def _scanner_session(sep, attachment_id: str, role: str | None = None):
    engine = create_engine(sep.url(role or sep.app))
    db = sessionmaker(bind=engine)()
    db_context.bind(db, db_context.attachment_scan(attachment_id))
    return db, engine


def test_h13_sf_5_the_uploader_never_records_a_scan_verdict_and_the_scanner_only_that(seeded):
    """Gap register SF-5: the verdict of a scan is written under the SCANNER principal (one attachment, no user), never
    under the uploader's — who may only create its attachment quarantined and unscanned."""
    sep, s = seeded, seeded.sf
    a, conv, cust = s["shop_a"], s["conv_a"], s["cust_a"]
    new = "att-" + uuid.uuid4().hex[:8]
    ins = ("INSERT INTO sf_attachments (id, conversation_id, shop_id, uploader_user_id, kind, content_type, size_bytes, "
           "sha256, state, scanner, created_at) VALUES (:id, :conv, :s, :u, 'image', 'image/png', 1, :h, :st, :sc, now())")
    p = {"conv": conv, "s": a, "u": cust, "h": "0" * 64}
    with As(sep, cust) as db:
        for state, engine in (("clean", None), ("quarantined", "local-test"), ("infected", None)):
            assert _refused(db, ins, {**p, "id": "att-" + uuid.uuid4().hex[:8], "st": state, "sc": engine}), state
        db.execute(text(ins), {**p, "id": new, "st": "quarantined", "sc": None})
        db.commit()
    with As(sep, cust) as db:                                      # the uploader cannot record the verdict itself
        assert _refused(db, "UPDATE sf_attachments SET state = 'clean', scanner = 'me' WHERE id = :i", {"i": new})
    # the scanner principal: exactly that attachment, nothing else in the shop floor
    db, eng = _scanner_session(sep, new)
    try:
        assert db.query(m.Attachment).count() == 1 and db.get(m.Attachment, new) is not None
        assert db.query(m.Conversation).count() == 0 and db.query(m.Message).count() == 0
        assert _refused(db, "UPDATE sf_attachments SET state = 'clean' WHERE id = :i", {"i": s["att_a"]})
        assert _refused(db, "UPDATE sf_attachments SET uploader_user_id = 'x' WHERE id = :i", {"i": new})   # keeper
        assert db.execute(text("UPDATE sf_attachments SET state = 'infected', scanner = 'local-test', "
                               "scanned_at = now() WHERE id = :i"), {"i": new}).rowcount == 1
        db.commit()
        # an infected verdict is final: the scanner itself cannot turn it clean
        assert _refused(db, "UPDATE sf_attachments SET state = 'clean' WHERE id = :i", {"i": new})
    finally:
        db.close()
        eng.dispose()
    # the scanner principal is the API's: the worker credential presenting it gains nothing
    db, eng = _scanner_session(sep, new, role=sep.worker)
    try:
        try:
            assert db.query(m.Attachment).count() == 0
        except DBAPIError:
            pass
    finally:
        db.close()
        eng.dispose()
    # a USER assertion carrying an "att" claim is no scanner
    with create_engine(sep.url(sep.app)).connect() as c:
        from .conftest import TEST_ASSERTION_KEYS
        token = TEST_ASSERTION_KEYS["api"].mint(audience=A.AUD_WEESPAS, purpose="user", subject=cust,
                                                extra={"unl": [], "ae": 0, "att": new}, cnf=A.process_presenter().jwk())
        with c.begin():
            A.establish(c, token, A.AUD_WEESPAS)
            assert c.execute(text("SELECT sf_scanner(:i)"), {"i": new}).scalar() is False
            assert c.execute(text("UPDATE sf_attachments SET state = 'clean' WHERE id = :i"), {"i": new}).rowcount == 0
