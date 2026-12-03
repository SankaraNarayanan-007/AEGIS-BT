import asyncio
import logging

log = logging.getLogger("voltguard.ws")


class Hub:
    """Fan-out of live events to WebSocket clients, restricted per owner."""

    def __init__(self):
        self.conns = {}
        self.loop = None

    async def connect(self, ws, user):
        await ws.accept()
        self.conns[ws] = (user.id, user.role == "admin")

    def disconnect(self, ws):
        self.conns.pop(ws, None)

    def publish(self, event: dict, owner_id: int):
        """Thread-safe: callable from the MQTT thread or a request thread."""
        if self.loop is None or not self.conns:
            return
        asyncio.run_coroutine_threadsafe(self._send(event, owner_id), self.loop)

    async def _send(self, event, owner_id):
        for ws, (uid, is_admin) in list(self.conns.items()):
            if is_admin or uid == owner_id:
                try:
                    await ws.send_json(event)
                except Exception:
                    self.conns.pop(ws, None)


hub = Hub()
