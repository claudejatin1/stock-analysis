"""One WebSocket per browser. In: {op: "subscribe"|"unsubscribe", kind, symbols}. Out: {type, data}."""

from __future__ import annotations

import asyncio
import contextlib
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..errors import MarketLabError
from ..intervals import get_interval

router = APIRouter()
MAX_MESSAGE = 64_000


@router.websocket("/ws")
async def ws(socket: WebSocket):
    await socket.accept()
    hub = socket.app.state.core.rt.hub
    client = hub.join()

    async def pump() -> None:
        while True:
            message = await client.queue.get()
            await socket.send_text(json.dumps(message))
            if message["type"] == "mode":  # the data source was replaced; the page reconnects to the new one
                await socket.close(1012)
                return

    async def heartbeat() -> None:
        while True:
            await asyncio.sleep(10)
            client.send({"type": "feed", "data": hub.status()})

    async def receive() -> None:
        while True:
            text = await socket.receive_text()
            if len(text) > MAX_MESSAGE:
                continue
            try:
                m = json.loads(text)
                op, kind, symbols = m["op"], m["kind"], m["symbols"]
                if kind.startswith("candle:"):
                    get_interval(kind[7:])
                elif kind not in ("ltp", "depth"):
                    raise MarketLabError(f"Unknown subscription '{kind}'.")
                if op == "subscribe":
                    unknown = hub.subscribe(client, kind, symbols[:1000])
                    if unknown:
                        client.send({"type": "error", "data": {"message": f"Not found: {', '.join(map(str, unknown[:5]))}"}})
                elif op == "unsubscribe":
                    hub.unsubscribe(client, kind, symbols)
            except MarketLabError as e:
                client.send({"type": "error", "data": {"message": e.message}})
            except (ValueError, KeyError, TypeError, AttributeError):
                client.send({"type": "error", "data": {"message": "Unreadable message."}})

    tasks = [asyncio.create_task(f()) for f in (pump, heartbeat, receive)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                t.result()
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        hub.leave(client)
