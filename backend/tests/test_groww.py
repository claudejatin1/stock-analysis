"""The Groww adapter against a fake SDK. No test talks to Groww."""

import base64
import json
import time

import growwapi
import pytest
import requests
from conftest import stock
from growwapi.groww import exceptions as gx

from marketlab.broker import groww
from marketlab.broker.base import describe_contract
from marketlab.broker.ratelimit import RateLimiter
from marketlab.config import Settings
from marketlab.errors import AuthRequired, NotConnected, NotPermitted, RateLimited, UpstreamError

SECRET = "shh-this-is-secret"


def jwt(exp: float) -> str:
    part = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{part({'alg': 'x'})}.{part({'exp': exp})}.sig"


class FakeSDK:
    logins: list = []
    login_error: Exception | None = None
    script: list = []

    def __init__(self, token):
        self.token = token

    @classmethod
    def get_access_token(cls, api_key, totp=None, secret=None):
        cls.logins.append("totp" if totp else "secret")
        if cls.login_error:
            raise cls.login_error
        return jwt(time.time() + 3600)

    def get_holdings_for_user(self, timeout=None):
        step = FakeSDK.script.pop(0) if FakeSDK.script else {"holdings": []}
        if isinstance(step, Exception):
            raise step
        return step


@pytest.fixture
def make(monkeypatch):
    FakeSDK.logins, FakeSDK.login_error, FakeSDK.script = [], None, []
    monkeypatch.setattr(growwapi, "GrowwAPI", FakeSDK)
    monkeypatch.setattr("keyring.get_password", lambda *a: None)

    def build(**kw):
        b = groww.GrowwBroker(Settings(_env_file=None, **kw))
        b.limiter = RateLimiter(sleep=lambda s: None)
        return b

    return build


KEY = {"groww_api_key": "k", "groww_api_secret": SECRET}


def test_every_sdk_method_used_exists():
    real = pytest.importorskip("growwapi.groww.client").GrowwAPI
    for name in ("get_access_token", "get_historical_candles", "get_expiries", "get_contracts", "get_option_chain", "get_quote", "get_ltp", "get_holdings_for_user", "get_positions_for_user", "get_order_list", "get_available_margin_details", "get_order_margin_details", "place_order", "cancel_order", "get_order_status"):
        assert callable(getattr(real, name)), name


def test_no_credentials(make):
    b = make()
    with pytest.raises(AuthRequired, match="No Groww credentials"):
        b.connect()
    assert b.status()["needs_user"]


def test_key_and_secret(make):
    b = make(**KEY)
    b.connect()
    s = b.status()
    assert s["state"] == "connected" and s["method"] == "key_secret" and s["expires_at"] > time.time()


def test_totp_is_preferred(make):
    b = make(**KEY, groww_totp_token="t", groww_totp_secret="JBSWY3DPEHPK3PXP")
    b.connect()
    assert FakeSDK.logins == ["totp"]


def test_rejected_login_says_what_to_do_and_hides_secrets(make):
    FakeSDK.login_error = gx.GrowwAPIException(msg=f"bad token {jwt(1)}xxxxxxxx", code="401")
    b = make(**KEY)
    with pytest.raises(AuthRequired, match="approved every day"):
        b.connect()
    text = json.dumps(b.status())
    assert SECRET not in text and jwt(1) not in text


def test_no_internet_is_not_a_wrong_password(make):
    FakeSDK.login_error = requests.ConnectionError("nope")
    b = make(**KEY)
    with pytest.raises(NotConnected, match="Could not reach") as e:
        b.connect()
    assert not isinstance(e.value, AuthRequired) and not b.status()["needs_user"]


def test_expired_session_signs_in_again_once(make):
    b = make(**KEY)
    b.connect()
    b._last_auth_attempt = 0
    FakeSDK.script = [gx.GrowwAPIAuthenticationException(), {"holdings": [{"a": 1}]}]
    assert b.holdings() == [{"a": 1}] and len(FakeSDK.logins) == 2


def test_expired_session_that_stays_expired(make):
    b = make(**KEY)
    b.connect()
    b._last_auth_attempt = 0
    FakeSDK.script = [gx.GrowwAPIAuthenticationException()] * 2
    with pytest.raises(AuthRequired):
        b.holdings()
    assert b.status()["state"] == "auth_required" and len(FakeSDK.logins) == 2
    with pytest.raises(NotConnected):  # does not hammer the login
        b.holdings()
    assert len(FakeSDK.logins) == 2


def test_error_kinds(make):
    b = make(**KEY)
    b.connect()
    FakeSDK.script = [gx.GrowwAPITimeoutException(), gx.GrowwAPIRateLimitException(), ValueError("not json")]
    with pytest.raises(UpstreamError) as e:
        b.holdings()
    assert e.value.details["retryable"]
    with pytest.raises(RateLimited):
        b.holdings()
    assert b.status()["rate_limit_events"]
    with pytest.raises(UpstreamError):
        b.holdings()


@pytest.mark.parametrize("error", [gx.GrowwAPIAuthorisationException(), gx.GrowwAPIException(msg="Access forbidden for this request.", code="403")])
def test_a_key_without_market_data_is_explained(make, monkeypatch, error):
    """Seen with a real key: sign-in and holdings work, every price request is a 403."""

    def refuse(*a, **k):
        raise error

    b = make(**KEY)
    b.connect()
    monkeypatch.setattr(FakeSDK, "get_historical_candles", refuse, raising=False)
    with pytest.raises(NotPermitted, match="subscription"):
        b.candles(stock(), "5m", 0, 1)
    s = b.status()
    assert s["state"] == "connected" and s["needs_user"] and "no access to market data" in s["message"]
    assert b.holdings() == []


def test_rate_limiter_waits_instead_of_exceeding():
    now = [0.0]
    lim = RateLimiter({"x": (3, 5)}, clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    stamps = []
    for _ in range(12):
        lim.acquire("x")
        stamps.append(now[0])
    for i in range(len(stamps)):
        assert sum(1 for t in stamps if stamps[i] <= t < stamps[i] + 1) <= 3
        assert sum(1 for t in stamps if stamps[i] <= t < stamps[i] + 60) <= 5


def test_instrument_rows():
    row = {"groww_symbol": "NSE-RELIANCE", "exchange": "NSE", "segment": "CASH", "trading_symbol": "RELIANCE", "tick_size": "5", "lot_size": "1", "expiry_date": "nan", "buy_allowed": "1"}
    i = groww.map_instrument(row)
    assert i.tick_size == 0.05 and i.expiry_date is None and i.buy_allowed
    assert groww.map_instrument({**row, "groww_symbol": ""}) is None


def test_expired_contract_symbols():
    c = describe_contract("NSE-NIFTY-02Jan25-24100-CE")
    assert (c.underlying_symbol, c.expiry_date, c.strike_price, c.instrument_type, c.expired) == ("NIFTY", "2025-01-02", 24100, "CE", True)
    assert describe_contract("NSE-NIFTY-02Jan25-FUT").instrument_type == "FUT"
    assert describe_contract("garbage") is None


def test_feed_values():
    t = groww.parse_feed_value("ltp", {"tsInMillis": 1798097000000.0, "ltp": 101.5, "volume": 10})
    assert t == {"ts": 1798097000.0, "ltp": 101.5, "volume": 10}
    assert groww.parse_feed_value("index", {"tsInMillis": 1, "value": 24000.5})["ltp"] == 24000.5
    assert groww.parse_feed_value("ltp", {"ltp": 0}) is None
    d = groww.parse_feed_value("depth", {"buyBook": {"2": {"price": 9, "qty": 1}, "1": {"price": 10, "qty": 5}}, "sellBook": {}})
    assert d["buy"][0] == {"price": 10, "qty": 5} and d["sell"] == []


def test_feed_uses_the_index_topic_for_indices():
    kinds = dict(groww.GrowwLiveFeed._by_kind("ltp", [stock(), stock("NSE-NIFTY", instrument_type="IDX")]))
    assert set(kinds) == {"ltp", "index"}
    assert groww.GrowwLiveFeed._by_kind("depth", [stock("NSE-NIFTY", instrument_type="IDX")]) == []
