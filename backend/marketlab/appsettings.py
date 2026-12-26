"""Preferences the person edits in the app. No credential is ever part of these."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .backtest.engine import Execution
from .charges import ChargeModel, default_schedule, merge
from .db import Database


class Notifications(BaseModel):
    in_app: bool = True
    browser: bool = False
    sound: bool = True


class AppSettings(BaseModel):
    mode: Literal["live", "demo"] | None = None  # overrides MARKETLAB_MODE once chosen in the app
    default_exchange: Literal["NSE", "BSE"] = "NSE"
    default_symbol: str = "NSE-NIFTY"
    default_interval: str = "15m"
    default_chart_type: str = "candles"
    default_watchlist: str | None = None
    theme: Literal["dark", "light"] = "dark"
    notifications: Notifications = Notifications()
    execution: Execution = Execution()
    paper_capital: float = Field(1_000_000, gt=0)
    rate_percent: float = Field(6.5, ge=0, le=20)  # for option pricing
    charges_override: dict[str, Any] = {}


class SettingsService:
    def __init__(self, db: Database):
        self.db = db
        doc = db.doc_get("meta", "settings") or {}
        try:
            self.value = AppSettings.model_validate(doc)
        except ValueError:
            self.value = AppSettings()
        self._model: ChargeModel | None = None

    def update(self, patch: dict) -> AppSettings:
        value = AppSettings.model_validate(merge(self.value.model_dump(), patch) | (
            {"charges_override": patch["charges_override"]} if "charges_override" in patch else {}
        ))
        ChargeModel(merge(default_schedule(), value.charges_override)).order("delivery", "NSE", "BUY", 100, 1, _today())
        self.value, self._model = value, None
        self.db.doc_put("meta", value.model_dump(), "settings")
        return value

    def charges(self, enabled: bool = True) -> ChargeModel:
        if self._model is None:
            self._model = ChargeModel(merge(default_schedule(), self.value.charges_override))
        return self._model if enabled else ChargeModel(self._model.schedule, enabled=False)


def _today():
    from datetime import date

    return date.today()
