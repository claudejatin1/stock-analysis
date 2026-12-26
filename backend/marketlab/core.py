"""Wires the services together. `Runtime` holds everything tied to one data source, so switching between real data
and demo data replaces all of it at once and nothing simulated can leak into the live side."""

from __future__ import annotations

import asyncio
import logging

from .account import Account
from .alerts import AlertEngine
from .appsettings import SettingsService
from .broker.base import Broker
from .broker.demo import DemoBroker
from .broker.groww import GrowwBroker
from .config import Settings
from .db import Database
from .errors import MarketLabError
from .feed import FeedHub
from .history import HistoryService
from .instruments import InstrumentManager
from .jobs import JobManager
from .options import OptionsService
from .paper import PaperBroker
from .research import Research
from .scanner import Scanner

log = logging.getLogger("marketlab")


class Runtime:
    def __init__(self, settings: Settings, db: Database, prefs: SettingsService, broker: Broker):
        self.broker, self.db = broker, db
        self.mode = "demo" if broker.simulated else "live"
        self.instruments = InstrumentManager(db, broker)
        self.history = HistoryService(db, broker, self.instruments)
        self.options = OptionsService(db, broker, self.instruments)
        self.hub = FeedHub(broker, self.instruments, self.history)
        self.alerts = AlertEngine(db, self.hub, self.history, self.instruments, self.options)
        self.paper = PaperBroker(db, self.hub, self.instruments, prefs)
        self.scanner = Scanner(db, self.instruments, self.history)
        self.research = Research(self.history, self.instruments)
        self.account = Account(broker, self.instruments, db, settings.enable_trading)
        self.instrument_error: str | None = None
        self._boot: asyncio.Task | None = None

    async def start(self) -> None:
        if self.broker.simulated:
            await asyncio.to_thread(self.instruments.ensure)  # local and quick
        await self.hub.start()
        self.alerts.start()
        self.paper.start()
        if not self.broker.simulated:
            self._boot = asyncio.create_task(self._first_connect())

    async def _first_connect(self) -> None:
        try:
            await self.connect()
        except MarketLabError as e:
            log.warning("starting without a Groww session: %s", e.message)
        except Exception:  # noqa: BLE001
            log.exception("could not connect at startup")

    async def connect(self) -> None:
        """Sign in, refresh the instrument list if it is old, and bring the feed up."""
        try:
            await asyncio.to_thread(self.broker.connect)
        finally:
            self.hub.reconnect()
        try:
            await asyncio.to_thread(self.instruments.ensure)
            self.instrument_error = None
        except MarketLabError as e:
            self.instrument_error = e.message
            log.warning("instrument list: %s", e.message)
        self.alerts.load_all()
        self.paper.start()

    async def stop(self) -> None:
        if self._boot:
            self._boot.cancel()
        self.account.disable()
        await self.alerts.stop()
        await self.hub.stop()


class Core:
    def __init__(self, settings: Settings, broker: Broker | None = None, force_demo: bool = False):
        self.settings = settings
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = Database(settings.db_url)
        self.prefs = SettingsService(self.db)
        self.jobs = JobManager()
        self._switching = asyncio.Lock()
        mode = "demo" if force_demo else self.prefs.value.mode or settings.mode
        self.rt = Runtime(settings, self.db, self.prefs, broker or self._broker(mode))

    def _broker(self, mode: str) -> Broker:
        return DemoBroker() if mode == "demo" else GrowwBroker(self.settings)

    async def switch(self, mode: str) -> None:
        async with self._switching:
            if mode == self.rt.mode:
                return
            old = self.rt
            for job in self.jobs.list():
                if job["state"] in ("queued", "running"):
                    self.jobs.cancel(job["id"])
            new = Runtime(self.settings, self.db, self.prefs, self._broker(mode))
            await new.start()
            self.rt = new
            self.prefs.update({"mode": mode})
            for c in list(old.hub.clients):
                c.send({"type": "mode", "data": {"mode": mode}})
            await old.stop()

    async def close(self) -> None:
        self.jobs.shutdown()
        await self.rt.stop()
        self.db.close()
