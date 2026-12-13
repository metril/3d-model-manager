"""Loopback TCP forwarders for the proxy printers (stdlib only).

OrcaSlicer's Bambu plugin dials ``<printer ip>:8883`` (MQTT) and ``:990`` (FTPS + passive
ports). Each proxy printer owns a loopback address (127.0.1.N); every listener here pipes to
the matching port of the proxy service. ``reconcile`` makes the live set equal to the wanted
rules: new ones start, vanished or retargeted ones close together with their connections,
unchanged ones (and their open connections) are left alone. Runs one asyncio loop in a daemon
thread, so the launcher stays plain threaded code.
"""

import asyncio
import contextlib
import threading

Rules = dict  # {(listen_ip, listen_port): (target_host, target_port, kind)}


class Forwarders:
    def __init__(self, on_change=None) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, daemon=True, name="forwarders")
        self._thread.start()
        self._servers: dict = {}  # key -> (target, asyncio.Server, set(writers))
        self._mqtt: dict = {}  # key -> number of open upstream-connected MQTT sessions
        self._lock = threading.Lock()
        self.on_change = on_change  # called (no args) whenever the MQTT connection count changes
        self.errors: dict = {}

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _call(self, coro, timeout: float = 15.0):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    # -- public -----------------------------------------------------------------------------

    def reconcile(self, rules: Rules) -> None:
        self._call(self._reconcile(dict(rules)))

    def stop(self) -> None:
        self.reconcile({})

    def listening(self) -> set:
        return set(self._servers)

    def connected(self, ip: str | None = None) -> bool:
        with self._lock:
            return any(n > 0 and (ip is None or k[0] == ip) for k, n in self._mqtt.items())

    # -- internals --------------------------------------------------------------------------

    async def _reconcile(self, rules: Rules) -> None:
        for key in list(self._servers):
            target, srv, writers = self._servers[key]
            if key not in rules or rules[key] != target:
                del self._servers[key]
                srv.close()
                for w in list(writers):
                    with contextlib.suppress(Exception):
                        w.close()
                await srv.wait_closed()
        for key, target in rules.items():
            if key in self._servers:
                continue
            writers: set = set()
            try:
                srv = await asyncio.start_server(
                    self._handler(key, target, writers), key[0], key[1]
                )
            except OSError as e:  # one busy port must not take the others down
                self.errors[key] = str(e)
                print(f"forwarder {key[0]}:{key[1]} failed: {e}", flush=True)
                continue
            self.errors.pop(key, None)
            self._servers[key] = (target, srv, writers)
        for key in list(self.errors):
            if key not in rules:
                del self.errors[key]
        with self._lock:
            for key in [k for k in self._mqtt if k not in self._servers]:
                self._mqtt.pop(key)
        self._notify()

    def _notify(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception as e:  # noqa: BLE001
                print(f"forwarder on_change failed: {e}", flush=True)

    def _handler(self, key, target, writers: set):
        host, port, kind = target

        async def handle(reader, writer):
            writers.add(writer)
            up = None
            counted = False
            try:
                try:
                    up_r, up = await asyncio.wait_for(asyncio.open_connection(host, port), 10)
                except (TimeoutError, OSError):
                    return
                writers.add(up)
                if kind == "mqtt":
                    counted = True
                    with self._lock:
                        self._mqtt[key] = self._mqtt.get(key, 0) + 1
                    self._notify()
                await asyncio.gather(_pipe(reader, up), _pipe(up_r, writer))
            finally:
                for w in (writer, up):
                    if w is not None:
                        writers.discard(w)
                        with contextlib.suppress(Exception):
                            w.close()
                if counted:
                    with self._lock:
                        if key in self._mqtt:
                            self._mqtt[key] = max(0, self._mqtt[key] - 1)
                    self._notify()

        return handle


async def _pipe(r, w) -> None:
    """Copy r -> w; when either side ends, close w so the sibling pipe ends too."""
    try:
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
    except (OSError, asyncio.CancelledError):
        pass
    finally:
        with contextlib.suppress(Exception):
            w.close()
