"""Bambu LAN liveview (TLS port 6000) for the OrcaSlicer proxy printers.

The plugin's liveview dials ``<printer ip>:6000`` over TLS and sends an 80-byte auth packet:
``u32le 0x40, u32le 0x3000, 8 zero bytes, 32B user, 32B access code`` (NUL padded). The server
then streams frames: a 16-byte header (``u32le size, u32le itrack, u32le flags, u32le pad``)
and the JPEG. Frames are NOT fetched from the printer here (an A1 serves one camera client):
the connection registers as a viewer of printerd's camera worker and fans out its Redis frames.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import socket
import ssl
import struct
import time
import uuid
from collections.abc import Callable
from typing import Any

from app.services import camera_state as cs

log = logging.getLogger("virtual_printer.camera")

AUTH_LEN = 80
AUTH_MAGIC = (0x40, 0x3000)
_HDR = struct.Struct("<IIII")
MAX_CLIENTS = 4
MAX_FRAME = 1 << 20
AUTH_TIMEOUT_S = 10.0
FRAME_FLAGS = 1  # every JPEG is a sync frame


def auth_packet(user: str, code: str) -> bytes:
    return (
        struct.pack("<II", *AUTH_MAGIC)
        + bytes(8)
        + user.encode().ljust(32, b"\0")[:32]
        + code.encode().ljust(32, b"\0")[:32]
    )


def frame_packet(jpeg: bytes) -> bytes:
    return _HDR.pack(len(jpeg), 0, FRAME_FLAGS, 0) + jpeg


class CameraServer:
    def __init__(
        self,
        *,
        printer_id: int,
        access_code: str,
        cert_path: str,
        key_path: str,
        bind: str,
        port: int,
        redis_factory: Callable[[], Any],
    ):
        self.printer_id, self.access_code = printer_id, access_code
        self.cert_path, self.key_path = cert_path, key_path
        self.bind, self.port = bind, port
        self._redis_factory = redis_factory
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.cert_path, self.key_path)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        self._server = await asyncio.start_server(self._client, self.bind, self.port, ssl=ctx)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for w in list(self._writers):
            w.close()
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    @property
    def clients(self) -> int:
        return len(self._writers)

    def _auth_ok(self, p: bytes) -> bool:
        if len(p) != AUTH_LEN or struct.unpack_from("<II", p) != AUTH_MAGIC:
            return False
        user = p[16:48].rstrip(b"\0")
        code = p[48:80].rstrip(b"\0")
        return user == b"bblp" and hmac.compare_digest(code, self.access_code.encode())

    async def _client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        sock = w.get_extra_info("socket")
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        try:
            pkt = await asyncio.wait_for(r.readexactly(AUTH_LEN), AUTH_TIMEOUT_S)
            if not self._auth_ok(pkt):
                log.info("camera auth rejected (printer %s)", self.printer_id)
                return
            if len(self._writers) >= MAX_CLIENTS:
                return
            self._writers.add(w)
            await self._stream(r, w)
        except (asyncio.IncompleteReadError, ConnectionError, TimeoutError, ssl.SSLError, OSError):
            pass
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("camera session error")
        finally:
            self._writers.discard(w)
            with contextlib.suppress(OSError):
                w.close()

    async def _stream(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        redis = self._redis_factory()
        viewer = f"orca:{uuid.uuid4()}"
        pid = self.printer_id
        pubsub = redis.pubsub()
        # the client sends nothing after auth: a read that returns means it hung up
        gone = asyncio.create_task(r.read(1))
        try:
            await pubsub.subscribe(cs.frame_channel(pid))
            await cs.aadd_viewer(redis, pid, viewer)  # after subscribing: no frame is missed
            frame, _ = await cs.aget_frame_with_ts(redis, pid)
            if _valid(frame):
                w.write(frame_packet(frame))
                await asyncio.wait_for(w.drain(), 10)
            beat = time.monotonic()
            while not gone.done():
                msg = await pubsub.get_message(timeout=1.0)
                if msg is not None and msg["type"] == "message":
                    jpeg, _ts = cs.unpack_frame(msg["data"])
                    if _valid(jpeg) and not self._backed_up(w, len(jpeg)):
                        w.write(frame_packet(jpeg))
                        await asyncio.wait_for(w.drain(), 10)
                if time.monotonic() - beat >= cs.HEARTBEAT_S:
                    await cs.aadd_viewer(redis, pid, viewer)
                    beat = time.monotonic()
        finally:
            gone.cancel()
            with _shield():
                for step in (
                    cs.aremove_viewer(redis, pid, viewer),
                    pubsub.unsubscribe(cs.frame_channel(pid)),
                    pubsub.aclose(),
                    redis.aclose(),
                ):
                    with contextlib.suppress(Exception):
                        await step

    @staticmethod
    def _backed_up(w: asyncio.StreamWriter, frame_len: int) -> bool:
        """A slow client: drop this frame rather than queue behind it."""
        return w.transport.get_write_buffer_size() > frame_len


def _valid(jpeg: bytes | None) -> bool:
    """The plugin aborts on anything that is not a whole JPEG."""
    return (
        bool(jpeg)
        and len(jpeg) <= MAX_FRAME
        and jpeg[:2] == b"\xff\xd8"
        and jpeg[-2:] == b"\xff\xd9"
    )


def _shield():
    import anyio

    return anyio.CancelScope(shield=True)
