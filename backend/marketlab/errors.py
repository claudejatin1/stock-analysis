"""Errors the API turns into clear messages for the person using the app."""


class MarketLabError(Exception):
    status = 400
    code = "error"

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.message = message
        self.details = details


class NotFound(MarketLabError):
    status = 404
    code = "not_found"


class NotConnected(MarketLabError):
    """No usable Groww session."""

    status = 503
    code = "not_connected"


class AuthRequired(NotConnected):
    """Groww rejected the login and a person has to act (approve the key, fix credentials)."""

    code = "auth_required"


class RateLimited(MarketLabError):
    status = 429
    code = "rate_limited"


class UpstreamError(MarketLabError):
    status = 502
    code = "upstream_error"


class NotPermitted(UpstreamError):
    """Signed in, but Groww does not give this key what was asked. Asking again cannot help."""

    status = 403
    code = "not_permitted"


class Unsupported(MarketLabError):
    status = 501
    code = "unsupported"


class Cancelled(MarketLabError):
    status = 409
    code = "cancelled"
