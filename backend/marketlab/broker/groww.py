"""The official Groww Trading API, through the official `growwapi` SDK (methods verified against 1.5.0).

Every call runs in a worker thread. Secrets live only in this process: they are never logged, returned by the
API or written to the database."""

from __future__ import annotations

import base64
import importlib.metadata
import json
import logging
import os
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from .. import timeutil
from ..config import Settings
from ..errors import AuthRequired, MarketLabError, NotConnected, NotPermitted, RateLimited, UpstreamError
from ..intervals import get_interval
from .base import Instrument
from .ratelimit import RateLimiter

log = logging.getLogger("marketlab.groww")
TIMEOUT = 20
FEED_LIMIT = 1000  # documented maximum live subscriptions
MARKET_DATA = {"get_quote", "get_ltp", "get_historical_candles", "get_expiries", "get_contracts", "get_option_chain"}
NO_DATA = (
    "Groww signed you in, but this key has no access to market data. Prices, candles and option chains need an active "
    "Groww Trading API subscription. Check it at groww.in/trade-api, then make a new key and reconnect."
)
_SECRETISH = re.compile(r"(eyJ[\w-]{8,}\.[\w.-]+|Bearer\s+\S+)")


def redact(text: str) -> str:
    return _SECRETISH.sub("[hidden]", str(text))[:400]


def token_expiry(token: str) -> float | None:
    """The `exp` claim of a JWT access token, when it has one."""
    try:
        payload = token.split(".")[1]
        exp = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("exp")
        return float(exp) if exp else None
    except Exception:
        return None


def _num(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _int(value: Any) -> int | None:
    n = _num(value)
    return None if n is None else int(n)


def _text(value: Any) -> str | None:
    s = "" if value is None else str(value).strip()
    return None if s in ("", "nan", "NaN", "None") else s


def map_instrument(row: dict) -> Instrument | None:
    """One row of Groww's instrument file. Rows without a symbol, exchange or segment are skipped."""
    symbol, exchange, segment = _text(row.get("groww_symbol")), _text(row.get("exchange")), _text(row.get("segment"))
    trading = _text(row.get("trading_symbol"))
    if not (symbol and exchange and segment and trading):
        return None
    tick = _num(row.get("tick_size"))
    # The file gives cash-market ticks in paise ("5" for RELIANCE) and derivative ticks in rupees ("0.05").
    if tick is not None and segment == "CASH" and tick >= 1:
        tick /= 100
    expiry = _text(row.get("expiry_date"))
    return Instrument(
        groww_symbol=symbol,
        exchange=exchange,
        segment=segment,
        trading_symbol=trading,
        exchange_token=_text(row.get("exchange_token")),
        name=_text(row.get("name")) or trading,
        instrument_type=_text(row.get("instrument_type")),
        series=_text(row.get("series")),
        isin=_text(row.get("isin")),
        underlying_symbol=_text(row.get("underlying_symbol")),
        expiry_date=expiry[:10] if expiry else None,
        strike_price=_num(row.get("strike_price")),
        lot_size=_int(row.get("lot_size")) or 1,
        tick_size=tick or 0.05,
        freeze_quantity=_int(row.get("freeze_quantity")),
        buy_allowed=_text(row.get("buy_allowed")) not in ("0", "0.0", "False", "false"),
        sell_allowed=_text(row.get("sell_allowed")) not in ("0", "0.0", "False", "false"),
        expired=False,
    )


class GrowwBroker:
    source = "groww"
    simulated = False

    def __init__(self, settings: Settings):
        self._settings = settings
        self._api: Any = None
        self._lock = threading.RLock()
        self._last_auth_attempt = 0.0
        self.limiter = RateLimiter()
        self.errors: deque[dict] = deque(maxlen=50)
        self.last_success: float | None = None
        self.auth: dict[str, Any] = {
            "state": "not_connected",
            "method": None,
            "message": "Not connected yet.",
            "needs_user": False,
            "connected_at": None,
            "expires_at": None,
            "data_blocked": False,
        }

    # ── session ──
    def now(self) -> float:
        return time.time()

    def _login_methods(self) -> list[tuple[str, Callable[[], str]]]:
        from growwapi import GrowwAPI

        s = self._settings
        key, secret = s.secret("groww_api_key"), s.secret("groww_api_secret")
        totp_token, totp_secret = s.secret("groww_totp_token"), s.secret("groww_totp_secret")
        access = s.secret("groww_access_token")
        methods: list[tuple[str, Callable[[], str]]] = []
        if totp_secret and (totp_token or key):

            def totp_login() -> str:
                import pyotp

                code = pyotp.TOTP(totp_secret.replace(" ", "")).now()
                return GrowwAPI.get_access_token(api_key=totp_token or key, totp=code)

            methods.append(("totp", totp_login))
        if key and secret:
            methods.append(("key_secret", lambda: GrowwAPI.get_access_token(api_key=key, secret=secret)))
        if access:
            methods.append(("access_token", lambda: access))
        wanted = s.groww_auth_method.lower()
        if wanted != "auto":
            methods = [m for m in methods if m[0] == wanted]
        return methods

    def connect(self) -> None:
        """Log in and create the SDK client. Raises AuthRequired with what the person has to do."""
        from growwapi import GrowwAPI

        with self._lock:
            self._api = None
            self._last_auth_attempt = time.time()
            methods = self._login_methods()
            if not methods:
                self._auth_failed(
                    None,
                    "No Groww credentials are configured. Add an API key and secret, or a TOTP token and secret, "
                    "to the .env file next to the app (or run `python -m marketlab.credentials set`), then reconnect.",
                )
            problems = []
            for name, login in methods:
                self.auth.update(state="connecting", method=name, message="Signing in to Groww", needs_user=False)
                try:
                    self.limiter.acquire("auth")
                    token = login()
                    if not isinstance(token, str) or not token:
                        raise UpstreamError("Groww's login answer had no access token.")
                    self._api = GrowwAPI(token)
                    self.auth.update(
                        state="connected",
                        message="Signed in to Groww.",
                        connected_at=time.time(),
                        expires_at=token_expiry(token),
                        needs_user=False,
                        data_blocked=False,
                    )
                    return
                except Exception as e:  # noqa: BLE001 - every login problem becomes a message
                    problems.append((name, self._login_message(name, e), self._is_network(e)))
                    self._record("login", e)
            if all(net for *_, net in problems):
                self.auth.update(state="error", message=problems[0][1], needs_user=False)
                raise NotConnected(problems[0][1])
            self._auth_failed(problems[-1][0], " ".join(dict.fromkeys(m for _, m, _ in problems)))

    def _auth_failed(self, method: str | None, message: str) -> None:
        self.auth.update(state="auth_required", method=method, message=message, needs_user=True, expires_at=None)
        raise AuthRequired(message)

    @staticmethod
    def _is_network(e: Exception) -> bool:
        import requests

        return isinstance(e, (requests.ConnectionError, requests.Timeout))

    def _login_message(self, method: str, e: Exception) -> str:
        if self._is_network(e):
            return "Could not reach api.groww.in. Check the internet connection or the network's allowed hosts."
        code = str(getattr(e, "code", ""))
        text = redact(e)
        if code == "429":
            return "Groww is limiting sign-ins right now. Wait a minute, then reconnect."
        if method == "key_secret":
            return (
                "Groww did not accept the API key and secret. Keys of this kind must be approved every day on the "
                f"Groww Cloud API Keys page; approve it, then reconnect. (Groww said: {text})"
            )
        if method == "totp":
            return f"Groww did not accept the TOTP login. Check the TOTP token and secret. (Groww said: {text})"
        return f"The access token was not accepted. (Groww said: {text})"

    def status(self) -> dict:
        try:
            version = importlib.metadata.version("growwapi")
        except importlib.metadata.PackageNotFoundError:
            version = None
        return {
            **self.auth,
            **({"needs_user": True, "message": NO_DATA} if self.auth["data_blocked"] else {}),
            "sdk_version": version,
            "last_success": self.last_success,
            "errors": list(self.errors)[::-1],
            "rate_limit_events": list(self.limiter.events)[::-1],
            "rate_limit_waits": self.limiter.waits,
            "rate_usage": self.limiter.usage(),
        }

    def _record(self, call: str, e: Exception) -> None:
        self.errors.append(
            {"time": time.time(), "call": call, "code": str(getattr(e, "code", "")) or None, "message": redact(e)}
        )
        log.warning("Groww call %s failed: %s", call, redact(e))

    def _call(self, kind: str, name: str, *args, _retry: bool = True, **kwargs) -> Any:
        """Run one SDK method under the rate limit, turning SDK errors into MarketLab errors."""
        from growwapi.groww import exceptions as gx

        if self._api is None:
            if self.auth["state"] == "auth_required" or time.time() - self._last_auth_attempt < 30:
                raise NotConnected(self.auth["message"])
            self.connect()
        api = self._api
        self.limiter.acquire(kind)
        try:
            result = getattr(api, name)(*args, **kwargs)
        except gx.GrowwAPIAuthenticationException as e:
            self._record(name, e)
            with self._lock:
                if _retry and (self._api is not api or time.time() - self._last_auth_attempt > 30):
                    if self._api is api:  # another thread may already have signed in again
                        self.auth.update(state="expired", message="The Groww session expired. Signing in again.")
                        self.connect()
                    return self._call(kind, name, *args, _retry=False, **kwargs)
            self._api = None
            self.auth.update(
                state="auth_required",
                needs_user=True,
                message="Groww says the session is expired or invalid. Reconnect to sign in again.",
            )
            raise AuthRequired(self.auth["message"]) from e
        except gx.GrowwAPIRateLimitException as e:
            self._record(name, e)
            self.limiter.penalize(kind, 5)
            raise RateLimited("Groww's rate limit was reached. MarketLab pauses and tries again.") from e
        except gx.GrowwAPITimeoutException as e:
            self._record(name, e)
            raise UpstreamError("Groww took too long to answer.", retryable=True) from e
        except gx.BaseGrowwException as e:
            self._record(name, e)
            code = str(getattr(e, "code", ""))
            if code == "403" or isinstance(e, gx.GrowwAPIAuthorisationException):
                if name in MARKET_DATA:
                    self.auth["data_blocked"] = True
                    raise NotPermitted(NO_DATA) from e
                raise NotPermitted("This Groww API key has no permission for that request.") from e
            raise UpstreamError(
                f"Groww rejected the request: {redact(e)}", retryable=code.startswith("5"), groww_code=code
            ) from e
        except MarketLabError:
            raise
        except Exception as e:  # connection problems, or an answer that is not JSON
            self._record(name, e)
            raise UpstreamError("Could not get a valid answer from Groww.", retryable=True) from e
        self.last_success = time.time()
        if name in MARKET_DATA:
            self.auth["data_blocked"] = False
        return result

    # ── instruments and market data ──
    def instruments(self) -> list[Instrument]:
        """Groww's instrument file. It is public, so it loads without signing in."""
        import io

        import pandas as pd
        import requests
        from growwapi import GrowwAPI

        self.limiter.acquire("data")
        try:
            response = requests.get(GrowwAPI.INSTRUMENT_CSV_URL, timeout=90)
            response.raise_for_status()
        except requests.RequestException as e:
            self._record("instrument_csv", e)
            raise UpstreamError("Could not download Groww's instrument file.", retryable=True) from e
        df = pd.read_csv(io.BytesIO(response.content), dtype=str)
        missing = {"groww_symbol", "exchange", "segment", "trading_symbol"} - set(df.columns)
        if missing:
            raise UpstreamError(f"Groww's instrument file changed: columns {sorted(missing)} are missing.")
        self.last_success = time.time()
        rows = (map_instrument(r) for r in df.to_dict("records"))
        return [r for r in rows if r and r.segment in ("CASH", "FNO") and r.exchange in ("NSE", "BSE")]

    def quote(self, inst: Instrument) -> dict:
        return self._call(
            "live",
            "get_quote",
            trading_symbol=inst.trading_symbol,
            exchange=inst.exchange,
            segment=inst.segment,
            timeout=TIMEOUT,
        )

    def ltp(self, items: list[Instrument]) -> dict[str, float]:
        """Last prices by groww_symbol, 50 instruments per request (the documented maximum)."""
        out: dict[str, float] = {}
        for segment in ("CASH", "FNO"):
            group = [i for i in items if i.segment == segment]
            for k in range(0, len(group), 50):
                part = group[k : k + 50]
                keys = tuple(i.quote_key for i in part)
                data = self._call("live", "get_ltp", exchange_trading_symbols=keys, segment=segment, timeout=TIMEOUT)
                for i in part:
                    price = _num(data.get(i.quote_key))
                    if price is not None:
                        out[i.groww_symbol] = price
        return out

    def candles(self, inst: Instrument, interval: str, start: int, end: int) -> list:
        data = self._call(
            "data",
            "get_historical_candles",
            exchange=inst.exchange,
            segment=inst.segment,
            groww_symbol=inst.groww_symbol,
            start_time=timeutil.groww_time(start),
            end_time=timeutil.groww_time(end),
            candle_interval=get_interval(interval).groww,
            timeout=60,
        )
        rows = data.get("candles")
        if rows is None:
            raise UpstreamError("Groww's candle answer had no 'candles' field.", retryable=True)
        return rows

    def expiries(self, exchange: str, underlying: str, year: int | None = None, month: int | None = None) -> list[str]:
        data = self._call(
            "data",
            "get_expiries",
            exchange=exchange,
            underlying_symbol=underlying,
            year=year,
            month=month,
            timeout=TIMEOUT,
        )
        return sorted(str(d)[:10] for d in data.get("expiries") or [])

    def contracts(self, exchange: str, underlying: str, expiry: str) -> list[str]:
        data = self._call(
            "data",
            "get_contracts",
            exchange=exchange,
            underlying_symbol=underlying,
            expiry_date=expiry,
            timeout=TIMEOUT,
        )
        return [str(c) for c in data.get("contracts") or []]

    def option_chain(self, exchange: str, underlying: str, expiry: str) -> dict:
        return self._call(
            "live", "get_option_chain", exchange=exchange, underlying=underlying, expiry_date=expiry, timeout=TIMEOUT
        )

    # ── account ──
    def holdings(self) -> list[dict]:
        return self._call("data", "get_holdings_for_user", timeout=TIMEOUT).get("holdings") or []

    def positions(self) -> list[dict]:
        return self._call("data", "get_positions_for_user", timeout=TIMEOUT).get("positions") or []

    def orders(self) -> list[dict]:
        """Today's orders. The SDK only sends paging when a segment is given, so each segment is paged."""
        out: list[dict] = []
        for segment in ("CASH", "FNO"):
            for page in range(10):
                data = self._call("data", "get_order_list", page=page, segment=segment, timeout=TIMEOUT)
                rows = data.get("order_list") or []
                out.extend(rows)
                if len(rows) < 25:
                    break
        return out

    def margin(self) -> dict:
        return self._call("data", "get_available_margin_details", timeout=TIMEOUT)

    def order_margin(self, segment: str, orders: list[dict]) -> dict:
        return self._call("data", "get_order_margin_details", segment=segment, orders=orders, timeout=TIMEOUT)

    def place_order(self, **params) -> dict:
        return self._call("orders", "place_order", timeout=TIMEOUT, _retry=False, **params)

    def cancel_order(self, groww_order_id: str, segment: str) -> dict:
        return self._call(
            "orders", "cancel_order", groww_order_id=groww_order_id, segment=segment, timeout=TIMEOUT, _retry=False
        )

    def order_status(self, groww_order_id: str, segment: str) -> dict:
        return self._call("orders", "get_order_status", groww_order_id=groww_order_id, segment=segment, timeout=TIMEOUT)

    def make_feed(self, on_tick: Callable[[str, str, dict], None]) -> GrowwLiveFeed:
        return GrowwLiveFeed(self, on_tick)


KINDS = {"ltp": "subscribe_ltp", "index": "subscribe_index_value", "depth": "subscribe_market_depth"}
GETTERS = {"ltp": "get_ltp", "index": "get_index_value", "depth": "get_market_depth"}


class GrowwLiveFeed:
    """GrowwFeed (NATS over WebSocket) wrapped for a server. The SDK's callback only says which topic changed;
    values are read with the documented getters, a few times a second, for all changed instruments at once."""

    def __init__(self, broker: GrowwBroker, on_tick: Callable[[str, str, dict], None]):
        self._broker = broker
        self._on_tick = on_tick
        self._feed: Any = None
        self._symbols: dict[tuple[str, str, str, str], str] = {}
        self._dirty: set[tuple[str, str, str, str]] = set()
        self._dirty_lock = threading.Lock()
        self._account_dirty: set[str] = set()
        self._stop = threading.Event()

    def connect(self) -> None:
        from growwapi import GrowwFeed

        if self._broker._api is None:
            self._broker.connect()
        # GrowwFeed's constructor runs its own event loop, so it must be built in a plain worker thread.
        self._feed = GrowwFeed(self._broker._api)
        self._protect_credential_files()
        threading.Thread(target=self._pump, daemon=True, name="groww-feed-pump").start()
        for method in ("subscribe_equity_order_updates", "subscribe_fno_order_updates", "subscribe_fno_position_updates"):
            try:
                getattr(self._feed, method)(on_data_received=self._account_changed)
            except Exception as e:  # noqa: BLE001 - account updates are optional; prices still work
                self._broker._record(method, e)

    @staticmethod
    def _protect_credential_files() -> None:
        """The SDK writes its short-lived socket token to a.creds and b.creds in its own folder and rereads them
        when it reconnects. Make them readable by this user only."""
        from growwapi.common import files

        for name in ("a.creds", "b.creds"):
            try:
                os.chmod(os.path.join(files.get_cwd(), name), 0o600)
            except OSError:
                pass

    def connected(self) -> bool:
        sock = getattr(getattr(self._feed, "_nats_client", None), "_socket", None)
        return bool(getattr(sock, "is_connected", False))

    @staticmethod
    def _spec(items: list[Instrument]) -> list[dict]:
        return [{"exchange": i.exchange, "segment": i.segment, "exchange_token": i.exchange_token} for i in items]

    def subscribe(self, kind: str, items: list[Instrument]) -> None:
        for name, group in self._by_kind(kind, items):
            for i in group:
                self._symbols[(name, i.exchange, i.segment, str(i.exchange_token))] = i.groww_symbol
            getattr(self._feed, KINDS[name])(self._spec(group), on_data_received=self._changed)

    def unsubscribe(self, kind: str, items: list[Instrument]) -> None:
        for name, group in self._by_kind(kind, items):
            getattr(self._feed, "un" + KINDS[name])(self._spec(group))

    @staticmethod
    def _by_kind(kind: str, items: list[Instrument]):
        items = [i for i in items if i.exchange_token]
        if kind == "depth":
            groups = {"depth": [i for i in items if not i.is_index]}
        else:
            groups = {"ltp": [i for i in items if not i.is_index], "index": [i for i in items if i.is_index]}
        return [(k, v) for k, v in groups.items() if v]

    def _changed(self, meta: dict) -> None:
        feed_type = {"ltp": "ltp", "index_value": "index", "market_depth": "depth"}.get(meta.get("feed_type"))
        if feed_type:
            with self._dirty_lock:
                self._dirty.add((feed_type, meta["exchange"], meta["segment"], str(meta["feed_key"])))

    def _account_changed(self, meta: dict) -> None:
        with self._dirty_lock:
            self._account_dirty.add(str(meta.get("feed_type")))

    def _pump(self) -> None:
        while not self._stop.wait(0.25):
            with self._dirty_lock:
                dirty, self._dirty = self._dirty, set()
                account, self._account_dirty = self._account_dirty, set()
            for kind in {d[0] for d in dirty}:
                try:
                    data = getattr(self._feed, GETTERS[kind])()
                except Exception as e:  # noqa: BLE001 - raced with an unsubscribe; the next tick retries
                    log.debug("feed read failed: %s", redact(e))
                    continue
                for key in (d for d in dirty if d[0] == kind):
                    value = data.get(key[1], {}).get(key[2], {}).get(key[3])
                    symbol = self._symbols.get(key)
                    if value and symbol:
                        tick = parse_feed_value(kind, value)
                        if tick:
                            self._on_tick("depth" if kind == "depth" else "ltp", symbol, tick)
            for what in account:
                self._on_tick("account", what, {})

    def close(self) -> None:
        self._stop.set()
        client = getattr(self._feed, "_nats_client", None)
        self._feed = None
        if client is not None:
            try:
                import asyncio

                asyncio.run_coroutine_threadsafe(client._socket.close(), client._loop).result(5)
                client._loop.call_soon_threadsafe(client._loop.stop)
            except Exception as e:  # noqa: BLE001
                log.debug("feed close: %s", redact(e))


def parse_feed_value(kind: str, value: dict) -> dict | None:
    """Normalise get_ltp / get_index_value / get_market_depth entries. Exchange time arrives in milliseconds."""
    ts = _num(value.get("tsInMillis"))
    ts = None if not ts else (ts / 1000 if ts > 1e11 else ts)
    if kind == "depth":

        def side(book: Any) -> list[dict]:
            levels = sorted((book or {}).items(), key=lambda kv: int(kv[0]))[:5]
            rows = [{"price": _num(v.get("price")), "qty": _num(v.get("qty")) or 0} for _, v in levels]
            return [r for r in rows if r["price"]]

        return {"ts": ts, "buy": side(value.get("buyBook")), "sell": side(value.get("sellBook"))}
    price = _num(value.get("ltp") if kind == "ltp" else value.get("value"))
    if not price:
        return None
    tick = {"ts": ts, "ltp": price}
    for src, dst in (("volume", "volume"), ("openInterest", "oi")):
        extra = _num(value.get(src))
        if extra:
            tick[dst] = extra
    return tick
