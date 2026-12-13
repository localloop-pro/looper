"""onboard_sms units: env parsing, E.164 mapping, Twilio request shape, limiter.

No real network: Twilio is reached through an httpx.MockTransport client.
"""
import json
import logging
from datetime import datetime, timezone

import httpx
import pytest

from models import OnboardSmsSend
from services import onboard_sms as sms

TWILIO_VARS = (
    "TWILIO_ACCOUNT_SID", "TWILIO_API_KEY_SID", "TWILIO_API_KEY_SECRET",
    "TWILIO_AUTH_TOKEN", "TWILIO_FROM_NUMBER", "TWILIO_MESSAGING_SERVICE_SID",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, db):
    for var in (*TWILIO_VARS, "LOOPER_SMS_DAILY_CAP", "LOOPER_SMS_RATE_SALT"):
        monkeypatch.delenv(var, raising=False)
    sms.rate_limiter.clear()
    yield
    sms.rate_limiter.clear()


def _cfg(**kw):
    base = dict(account_sid="AC1", auth_username="AC1", auth_password="tok",
                from_number="+15550001111", messaging_service_sid=None)
    base.update(kw)
    return sms.TwilioConfig(**base)


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


# --- config -----------------------------------------------------------------

def test_config_none_without_account_sid(monkeypatch):
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "t")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+1555")
    assert sms.twilio_config_from_env() is None


def test_config_none_without_credentials(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC1")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+1555")
    assert sms.twilio_config_from_env() is None


def test_config_none_without_sender(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC1")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "t")
    assert sms.twilio_config_from_env() is None


def test_config_api_key_wins_over_auth_token(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC1")
    monkeypatch.setenv("TWILIO_API_KEY_SID", "SK1")
    monkeypatch.setenv("TWILIO_API_KEY_SECRET", "sec")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "t")
    monkeypatch.setenv("TWILIO_MESSAGING_SERVICE_SID", "MG1")
    cfg = sms.twilio_config_from_env()
    assert (cfg.auth_username, cfg.auth_password) == ("SK1", "sec")
    assert cfg.messaging_service_sid == "MG1" and cfg.from_number is None


def test_config_auth_token_uses_account_sid_as_username(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", " AC1 ")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "t")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+1555")
    cfg = sms.twilio_config_from_env()
    assert (cfg.auth_username, cfg.auth_password) == ("AC1", "t")


def test_api_key_sid_without_secret_falls_back_to_token(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC1")
    monkeypatch.setenv("TWILIO_API_KEY_SID", "SK1")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "t")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+1555")
    assert sms.twilio_config_from_env().auth_username == "AC1"


# --- small helpers ----------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("0412345678", "+61412345678"),
    ("+61412345678", "+61412345678"),
    ("041234567", "041234567"),       # wrong length: left untouched
    ("12345", "12345"),
])
def test_mobile_to_e164(raw, expected):
    assert sms.mobile_to_e164(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    (None, sms.DEFAULT_SMS_DAILY_CAP),
    ("", sms.DEFAULT_SMS_DAILY_CAP),
    ("abc", sms.DEFAULT_SMS_DAILY_CAP),
    ("50", 50),
    ("-5", 0),
    ("0", 0),
])
def test_daily_cap_from_env(monkeypatch, raw, expected):
    if raw is not None:
        monkeypatch.setenv("LOOPER_SMS_DAILY_CAP", raw)
    assert sms.sms_daily_cap_from_env() == expected


def test_hashed_key_is_salted_and_hides_number(monkeypatch):
    a = sms.hashed_mobile_key("0412345678")
    assert "0412345678" not in a and len(a) == 64
    monkeypatch.setenv("LOOPER_SMS_RATE_SALT", "other")
    assert sms.hashed_mobile_key("0412345678") != a


def test_utc_day_start_handles_naive_and_offset():
    naive = datetime(2026, 12, 10, 15, 30, 5)
    assert sms._utc_day_start(naive) == datetime(2026, 12, 10, tzinfo=timezone.utc)
    from datetime import timedelta
    # 02:00 on the 11th in +10:00 is still the 10th in UTC
    tz = timezone(timedelta(hours=10))
    assert sms._utc_day_start(datetime(2026, 12, 11, 2, tzinfo=tz)) == \
        datetime(2026, 12, 10, tzinfo=timezone.utc)


# --- Twilio request ---------------------------------------------------------

def test_send_uses_from_number_and_basic_auth():
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        seen["body"] = req.content.decode()
        seen["auth"] = req.headers["authorization"]
        return httpx.Response(201, json={})

    sms.send_join_code_via_twilio(_cfg(), "+61412345678", "ABC123", client=_client(handler))
    assert seen["url"] == "https://api.twilio.com/2010-04-01/Accounts/AC1/Messages.json"
    assert "From=%2B15550001111" in seen["body"] and "MessagingServiceSid" not in seen["body"]
    assert "ABC123" in seen["body"] and "To=%2B61412345678" in seen["body"]
    assert seen["auth"].startswith("Basic ")


def test_send_prefers_messaging_service():
    seen = {}

    def handler(req):
        seen["body"] = req.content.decode()
        return httpx.Response(201)

    cfg = _cfg(messaging_service_sid="MG9", from_number="+1555")
    sms.send_join_code_via_twilio(cfg, "+61412345678", "ABC123", client=_client(handler))
    assert "MessagingServiceSid=MG9" in seen["body"] and "From=" not in seen["body"]


def test_http_error_logs_status_only(caplog):
    caplog.set_level(logging.WARNING, logger="looper.onboard_sms")
    sms.send_join_code_via_twilio(
        _cfg(), "+61412345678", "SECRET1",
        client=_client(lambda r: httpx.Response(401, text="bad creds SECRET1")),
    )
    assert "Twilio HTTP 401" in caplog.text
    assert "SECRET1" not in caplog.text and "61412345678" not in caplog.text


def test_network_error_is_swallowed_and_logged(caplog):
    caplog.set_level(logging.WARNING, logger="looper.onboard_sms")

    def boom(req):
        raise httpx.ConnectError("down", request=req)

    sms.send_join_code_via_twilio(_cfg(), "+61412345678", "ABC123", client=_client(boom))
    assert "network error" in caplog.text


# --- limiter ----------------------------------------------------------------

def test_hourly_limit_per_mobile_then_other_mobile_ok():
    for _ in range(sms.ONBOARD_SMS_LIMIT_PER_HOUR):
        assert sms.rate_limiter.try_record("0400000001") == (True, None)
    assert sms.rate_limiter.try_record("0400000001") == (False, "rate_limit")
    assert sms.rate_limiter.allow("0400000002") is True


def test_daily_cap_zero_blocks_everything(monkeypatch):
    monkeypatch.setenv("LOOPER_SMS_DAILY_CAP", "0")
    assert sms.rate_limiter.try_record("0400000001") == (False, "daily_cap")
    assert sms.rate_limiter.allow("0400000001") is False


def test_daily_cap_counts_all_mobiles(monkeypatch):
    monkeypatch.setenv("LOOPER_SMS_DAILY_CAP", "2")
    assert sms.rate_limiter.allow("0400000001")
    assert sms.rate_limiter.allow("0400000002")
    assert sms.rate_limiter.try_record("0400000003") == (False, "daily_cap")


def test_limiter_stores_hash_not_number(db):
    sms.rate_limiter.allow("0400000001")
    rows = db.query(OnboardSmsSend).all()
    assert len(rows) == 1 and rows[0].mobile_key == sms.hashed_mobile_key("0400000001")
    assert "0400000001" not in rows[0].mobile_key


# --- deliver_join_code_sms --------------------------------------------------

def test_deliver_skipped_when_unconfigured(caplog, monkeypatch):
    caplog.set_level(logging.WARNING, logger="looper.onboard_sms")
    called = []
    monkeypatch.setattr(sms, "send_join_code_via_twilio", lambda *a, **k: called.append(a))
    sms.deliver_join_code_sms("0400000001")
    assert not called and "Twilio not configured" in caplog.text


def test_deliver_unknown_user_sends_nothing(monkeypatch):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC1")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "t")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+1555")
    called = []
    monkeypatch.setattr(sms, "send_join_code_via_twilio", lambda *a, **k: called.append(a))
    sms.deliver_join_code_sms("0400000077")
    assert not called


def test_deliver_logs_rate_limit_and_daily_cap(monkeypatch, caplog):
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC1")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "t")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+1555")
    caplog.set_level(logging.WARNING, logger="looper.onboard_sms")
    called = []
    monkeypatch.setattr(sms, "send_join_code_via_twilio", lambda *a, **k: called.append(a))

    monkeypatch.setattr(sms.rate_limiter, "try_record", lambda m: (False, "rate_limit"))
    sms.deliver_join_code_sms("0400000001")
    assert "rate limit" in caplog.text

    monkeypatch.setattr(sms.rate_limiter, "try_record", lambda m: (False, "daily_cap"))
    sms.deliver_join_code_sms("0400000001")
    assert "daily cap" in caplog.text
    assert not called
