"""Hardening round 2026-12-22 (weespas-followup, item 6): a code that could not be sent is not a silent success.

Before: `sms_service.send_otp` returned False (or the provider raised), `otp_service.deliver_code` threw the result
away, and the person was told "we've sent a code" — then waited for a message that was never coming. Nothing was
retried and nothing was said.

DECISION (from the auth design in services/auth_service.py: the code request "is not an account-existence oracle",
its delivery is deferred so that "a code was really texted" is not slower than "nothing was sent"):
  * the outcome of a send is recorded as a fact about the SMS SERVICE (otp_service.note_delivery);
  * while the service is known to be failing, EVERY request for a code — whatever the number, account or not — is
    answered 503 `sms_unavailable` with Retry-After, BEFORE a code is issued: honest, no oracle, no send budget spent;
  * a signed-in flow (phone / email change) sends at once and answers 503 at once, the useless code discarded;
  * nothing is resent automatically: one attempt per request; the person retries within the existing limits;
  * the code is in no log line, whatever fails.

The SMS provider is a FAKE with failure injection (no SMS is ever sent); Redis is the suite's real disposable one.
"""
from __future__ import annotations

import logging

import pytest

from PE.weespas.core.config import settings
from PE.weespas.services import auth_tasks, otp_service, sms_service

from tests.auth_helpers import all_redis_text, make_user, unique_phone
from tests.test_auth_flows import API, _bearer, _err, _signup, _signup_payload, _user_by_phone, ctx  # noqa: F401

LOGIN_CODE = f"{API}/auth/resend-otp"


class Provider:
    """The fake SMS adapter: records every attempt; fails on demand (returns False, or raises)."""

    def __init__(self, delivered: list):
        self.mode = "ok"
        self.attempts: list[tuple[str, str]] = []
        self.delivered = delivered                 # the suite's outbox: what actually reached a phone

    def __call__(self, phone: str, code: str) -> bool:
        self.attempts.append((phone, code))
        if self.mode == "raise":
            raise RuntimeError(f"provider exploded while sending {code}")
        if self.mode == "ok":
            self.delivered.append((phone, code))
        return self.mode == "ok"


@pytest.fixture
def provider(ctx, monkeypatch, caplog):  # noqa: F811
    fake = Provider(ctx.sms)
    monkeypatch.setattr(sms_service, "send_otp", fake)
    caplog.set_level(logging.DEBUG)
    return fake


def _clear_cooldowns(ctx):  # noqa: F811
    """The 60 s per-phone cooldown between two sends is not what these tests are about."""
    keys = list(ctx.redis.scan_iter("otp:cooldown:*"))
    if keys:
        ctx.redis.delete(*keys)


def _no_code_anywhere(provider, ctx, caplog):  # noqa: F811
    codes = {code for _, code in provider.attempts}
    assert codes, "the test sent nothing"
    text = "\n".join(r.getMessage() + " " + str(r.args) + " " + str(r.exc_text or "") for r in caplog.records)
    stored = all_redis_text(ctx.redis)
    for code in codes:
        assert code not in text, "a one-time code reached a log line"
        assert code not in stored, "a one-time code is stored in clear"


@pytest.mark.parametrize("mode", ["fail", "raise"])
def test_the_public_request_after_a_failed_send_says_the_code_could_not_be_sent(ctx, provider, caplog, mode):  # noqa: F811
    payload, _ = _signup(ctx)
    _clear_cooldowns(ctx)
    phone = payload["phone"]
    provider.mode = mode
    sent_before = len(provider.attempts)

    # the first request: delivery is deferred behind the response (no timing oracle) — it fails
    first = ctx.client.post(LOGIN_CODE, json={"phone": phone})
    assert first.status_code == 200 and len(provider.attempts) == sent_before + 1
    assert otp_service.sms_outage_retry_after() > 0

    # asking again: the truth, with when to retry — and NO further attempt, NO send budget spent
    again = ctx.client.post(LOGIN_CODE, json={"phone": phone})
    assert again.status_code == 503, again.text
    detail = _err(again)
    assert detail["code"] == "sms_unavailable" and "no code was sent" in detail["message"]
    assert 1 <= detail["retry_after"] <= int(settings.otp_send_cooldown_s)
    assert again.headers["retry-after"] == str(detail["retry_after"])
    assert len(provider.attempts) == sent_before + 1, "an automatic resend went out"

    # the same answer for a number that has no account: not an account-existence oracle
    stranger = ctx.client.post(LOGIN_CODE, json={"phone": unique_phone()})
    assert stranger.status_code == 503 and _err(stranger)["code"] == "sms_unavailable"
    assert _err(stranger)["message"].split("Please")[0] == detail["message"].split("Please")[0]
    # … and for a sign-up
    signup = ctx.client.post(f"{API}/auth/register", json=_signup_payload())
    assert signup.status_code == 503 and _err(signup)["code"] == "sms_unavailable"
    assert len(provider.attempts) == sent_before + 1
    _no_code_anywhere(provider, ctx, caplog)


def test_when_the_outage_is_over_the_next_request_is_sent_and_the_limits_were_not_spent(ctx, provider):  # noqa: F811
    payload, _ = _signup(ctx)
    _clear_cooldowns(ctx)
    phone = payload["phone"]
    provider.mode = "fail"
    assert ctx.client.post(LOGIN_CODE, json={"phone": phone}).status_code == 200      # fails behind the response
    for _ in range(5):                                                                 # five honest refusals
        assert ctx.client.post(LOGIN_CODE, json={"phone": phone}).status_code == 503
    attempts = len(provider.attempts)

    # the recorded outage expires by itself (the send cooldown); the provider is back
    ctx.redis.delete("auth:sms:outage")
    _clear_cooldowns(ctx)
    provider.mode = "ok"
    ok = ctx.client.post(LOGIN_CODE, json={"phone": phone})
    assert ok.status_code == 200, ok.text       # the refusals did not use up the 3 sends per 15 minutes
    assert len(provider.attempts) == attempts + 1 and provider.attempts[-1][0] == phone
    assert otp_service.sms_outage_retry_after() == 0
    # the code that arrived works
    done = ctx.client.post(f"{API}/auth/verify-otp", json={"phone": phone, "otp": provider.attempts[-1][1]})
    assert done.status_code == 200, done.text


def test_one_request_is_one_attempt_there_is_no_resend_storm(ctx, provider):  # noqa: F811
    payload, _ = _signup(ctx)
    _clear_cooldowns(ctx)
    provider.mode = "fail"
    before = len(provider.attempts)
    ctx.client.post(LOGIN_CODE, json={"phone": payload["phone"]})
    assert len(provider.attempts) == before + 1


def test_a_signed_in_change_answers_at_once_and_keeps_no_useless_code(ctx, provider, caplog):  # noqa: F811
    payload, _ = _signup(ctx)
    token = _bearer(_user_by_phone(ctx, payload["phone"]))
    _clear_cooldowns(ctx)
    provider.mode = "fail"
    r = ctx.client.post(f"{API}/me/email/start-change", json={"new_email": "new-address@example.test"}, headers=token)
    assert r.status_code == 503, r.text
    assert _err(r)["code"] == "sms_unavailable" and "retry-after" in r.headers
    with ctx.SM() as db:
        from PE.weespas.models.user import User
        user = db.query(User).filter(User.phone == payload["phone"]).one()
        assert user.pending_email is None, "a change was left pending on a code that was never sent"
    assert not list(ctx.redis.scan_iter("otp:code:*")), "the code that was never sent is still stored"
    _no_code_anywhere(provider, ctx, caplog)

    # the provider is back: the same request now sends and starts the change
    ctx.redis.delete("auth:sms:outage")
    _clear_cooldowns(ctx)
    provider.mode = "ok"
    ok = ctx.client.post(f"{API}/me/email/start-change", json={"new_email": "new-address@example.test"}, headers=token)
    assert ok.status_code == 200, ok.text


def test_the_worker_records_a_failed_send_and_does_not_repeat_it(ctx, provider, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "celery_send_otp_enabled", True)
    provider.mode = "fail"
    sealed = otp_service.seal_code("123456")
    assert auth_tasks.send_otp.apply(args=["+254712000001", sealed]).get() is False
    assert len(provider.attempts) == 1, "the worker resent a code by itself"
    assert otp_service.sms_outage_retry_after() > 0
    provider.mode = "ok"
    assert auth_tasks.send_otp.apply(args=["+254712000001", sealed]).get() is True
    assert otp_service.sms_outage_retry_after() == 0
