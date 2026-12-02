"""
The background service behind the Media remote plugin.

It owns the Bluetooth chip while it runs and answers the plugin on
127.0.0.1:<port>, one JSON object per line each way:

  -> {"cmd": "state"}            <- {"ok": true, "state": {...}}
  -> {"cmd": "play_pause"}       (also play, pause, next, previous,
                                  volume_up, volume_down)
  -> {"cmd": "pair"}             discoverable for two minutes
  -> {"cmd": "connect"}          reconnect to the last device
  -> {"cmd": "disconnect"}
  -> {"cmd": "forget"}           forget the paired device(s)
  -> {"cmd": "quit"}             stop and give Bluetooth back to the Kindle
  -> {"cmd": "watch"}            <- a state reply now, on every change and
                                    every 5 s, until the plugin hangs up

It exits by itself (giving Bluetooth back) if KOReader's process goes away.
`--demo` swaps the Kindle's chip for an emulated phone (no hardware needed).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import remote as R  # noqa: E402

log = logging.getLogger("btmedia")

DEVICE_NAME = "Kindle Remote"


class Service:
    def __init__(self, args) -> None:
        self.args = args
        self.data = args.data_dir
        os.makedirs(self.data, exist_ok=True)
        self.remote: R.MediaRemote | None = None
        self.chip = None
        self.transport = None
        self.stopping = asyncio.Event()
        self.error = ""
        self.changed = asyncio.Event()  # set (and replaced) on every state change

    # -- remembering the last device ----------------------------------------------

    @property
    def last_path(self) -> str:
        return os.path.join(self.data, "last_device.json")

    def last(self) -> dict:
        try:
            with open(self.last_path) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def last_device(self) -> str | None:
        return self.last().get("address")

    def on_change(self, state: dict) -> None:
        self.remember(state)
        self.on_change_push()

    def remember(self, state: dict) -> None:
        """Saves the connected device (and its name once known)."""
        peer = state.get("peer")
        if state.get("phase") == "connected" and peer and peer.get("address"):
            entry = {"address": peer["address"].split("/")[0], "name": peer.get("name") or ""}
            cls = self.remote.peer_class.get(entry["address"]) if self.remote else None
            old = self.last()
            if entry["address"] == old.get("address"):  # keep what's known already
                entry["name"] = entry["name"] or old.get("name") or ""
                entry["class"] = cls or old.get("class")
            else:
                entry["class"] = cls
            if entry != {k: old.get(k) for k in entry}:
                with open(self.last_path, "w") as f:
                    json.dump(entry, f)

    # -- Bluetooth ----------------------------------------------------------------

    async def open_device(self):
        from bumble import hci
        from bumble.device import Device
        from bumble.keys import JsonKeyStore

        if self.args.demo:
            from bumble.link import LocalLink
            import demo
            link = LocalLink()
            device = demo.emulated_device(link, demo.KINDLE, DEVICE_NAME)
            self.demo_phone = demo.Phone(link)
            return device

        from bumble.transport import open_transport
        import kindle
        self.chip = kindle.Chip()
        await asyncio.get_running_loop().run_in_executor(None, self.chip.take)
        self.transport = await asyncio.wait_for(open_transport(self.args.transport), 30)
        device = Device.with_hci(DEVICE_NAME, hci.Address("F0:F0:F0:F0:F0:F0"),
                                 self.transport.source, self.transport.sink)
        device.keystore = JsonKeyStore(namespace=None, filename=os.path.join(self.data, "keys.json"))
        return device

    async def start_bluetooth(self) -> None:
        device = await self.open_device()
        self.remote = R.MediaRemote(device, on_change=self.on_change, audio=self.args.audio)
        self.remote.configure()
        last = self.last()
        if last.get("class"):  # (a reconnect we start doesn't tell us the class)
            self.remote.peer_class[last["address"]] = last["class"]
        await asyncio.wait_for(device.power_on(), 20)
        await self.remote.start()
        log.info("Bluetooth ready as %s", device.public_address)
        if self.args.demo:
            # the demo phone pairs as a real one would: during pairing mode
            await self.demo_phone.start()
            await self.remote.set_discoverable(True, 30)
            asyncio.get_running_loop().call_later(2, lambda: asyncio.ensure_future(self.demo_phone.connect()))
        elif self.last_device():
            asyncio.ensure_future(self.remote.connect_to(self.last_device()))

    async def stop_bluetooth(self) -> None:
        if self.remote:
            try:
                await asyncio.wait_for(self.remote.disconnect(), 3)
            except Exception:  # noqa: BLE001
                pass
        if self.transport:
            try:
                await self.transport.close()
            except Exception:  # noqa: BLE001
                pass
        if self.chip:
            await asyncio.get_running_loop().run_in_executor(None, self.chip.give_back)

    # -- the plugin's commands ------------------------------------------------------

    def snapshot(self) -> dict:
        """The remote's state, plus the remembered device (for "Reconnect to …")."""
        last = self.last()
        known = (last.get("name") or last.get("address")) if last else None
        return dict(self.remote.snapshot(), known=known)

    async def handle(self, msg: dict) -> dict:
        cmd = msg.get("cmd")
        r = self.remote
        if cmd == "quit":
            self.stopping.set()
            return {"ok": True}
        if r is None:
            return {"ok": False, "error": self.error or "Starting…", "state": {"phase": "error" if self.error else "starting", "message": self.error}}
        if cmd == "state":
            return {"ok": True, "state": self.snapshot()}
        if cmd == "pair":
            await r.set_discoverable(True, 120)
        elif cmd == "connect":
            last = self.last_device()
            if not last:
                return {"ok": False, "error": "No paired device yet: tap Pair, then connect from your phone or PC."}
            asyncio.ensure_future(r.connect_to(last))
        elif cmd == "disconnect":
            await r.disconnect()
        elif cmd == "forget":
            await r.disconnect()
            try:
                os.remove(self.last_path)
            except OSError:
                pass
            if r.device.keystore:
                for name, _ in await r.device.keystore.get_all():
                    await r.device.keystore.delete(name)
        else:
            err = await r.command(cmd or "")
            if err:
                return {"ok": False, "error": err, "state": self.snapshot()}
        return {"ok": True, "state": self.snapshot()}

    async def watch(self, reader, writer) -> None:
        """Streams the state to the plugin: now, on each change and every 5 s.
        A position moving on alone isn't a change (the screen moves its clock
        by itself). Commands may come on the same connection: their replies are
        pushed like states, so the screen never waits for one."""
        lock = asyncio.Lock()

        async def send(reply: dict) -> None:
            async with lock:
                writer.write((json.dumps(reply) + "\n").encode())
                await writer.drain()

        async def commands() -> None:
            while line := await reader.readline():
                try:
                    reply = await self.handle(json.loads(line))
                except Exception as e:  # noqa: BLE001
                    log.exception("command failed")
                    reply = {"ok": False, "error": str(e)}
                await send(reply)
                self.on_change_push()

        task = asyncio.ensure_future(commands())
        sent_key, sent_at = None, 0.0
        loop = asyncio.get_running_loop()
        try:
            while not self.stopping.is_set() and not task.done():
                event = self.changed
                reply = await self.handle({"cmd": "state"})
                state = reply.get("state") or {}
                key = json.dumps({k: v for k, v in state.items()
                                  if k not in ("position_ms", "position_at")}, sort_keys=True)
                # a seek (the position not where it would be) also counts
                if key != sent_key or loop.time() - sent_at >= 5 or self.seeked(state):
                    await send(reply)
                    sent_key, sent_at = key, loop.time()
                    self.sent_position = (state.get("position_ms") or 0, loop.time(), state.get("status"))
                try:
                    await asyncio.wait_for(event.wait(), 5)
                    await asyncio.sleep(0.1)  # one update for a burst of changes
                except asyncio.TimeoutError:
                    pass
        finally:
            task.cancel()

    def seeked(self, state: dict) -> bool:
        last = getattr(self, "sent_position", None)
        if not last or state.get("status") != "playing" or last[2] != "playing":
            return False
        expected = last[0] + (asyncio.get_running_loop().time() - last[1]) * 1000
        return abs((state.get("position_ms") or 0) - expected) > 3000

    def on_change_push(self) -> None:
        event, self.changed = self.changed, asyncio.Event()
        event.set()

    async def client(self, reader, writer) -> None:
        try:
            while line := await reader.readline():
                msg = json.loads(line)
                if msg.get("cmd") == "watch":
                    await self.watch(reader, writer)
                    return
                try:
                    reply = await self.handle(msg)
                except Exception as e:  # noqa: BLE001
                    log.exception("command failed")
                    reply = {"ok": False, "error": str(e)}
                writer.write((json.dumps(reply) + "\n").encode())
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    # -- life cycle -----------------------------------------------------------------

    async def watch_parent(self) -> None:
        """Gives Bluetooth back if KOReader quits or crashes."""
        while self.args.parent_pid:
            await asyncio.sleep(5)
            if not os.path.exists(f"/proc/{self.args.parent_pid}"):
                log.info("KOReader is gone: stopping")
                self.stopping.set()
                return

    async def run(self) -> int:
        server = await asyncio.start_server(self.client, "127.0.0.1", self.args.port)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stopping.set)
        asyncio.ensure_future(self.watch_parent())
        try:
            await self.start_bluetooth()
        except Exception as e:  # noqa: BLE001
            log.exception("Bluetooth didn't start")
            self.error = str(e) or e.__class__.__name__
        await self.stopping.wait()
        server.close()
        await self.stop_bluetooth()
        log.info("stopped")
        return 0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=47321)
    p.add_argument("--transport", default="file:/dev/stpbt")
    p.add_argument("--data-dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data"))
    p.add_argument("--parent-pid", type=int, default=0)
    p.add_argument("--demo", action="store_true")
    p.add_argument("--audio", action="store_true", help="also act as headphones (A2DP)")
    p.add_argument("--log", default="")
    args = p.parse_args()
    handlers = [logging.StreamHandler()]
    if args.log:
        from logging.handlers import RotatingFileHandler
        # a fresh log each start, and never more than ~2 MB however long it runs
        handler = RotatingFileHandler(args.log, maxBytes=1_000_000, backupCount=1)
        handler.doRollover()
        handlers = [handler]
    logging.basicConfig(level=logging.INFO, handlers=handlers, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    # Bumble logs events it doesn't use (e.g. the phone's power-saving modes) as
    # warnings: noise, not problems
    logging.getLogger("bumble.host").setLevel(logging.ERROR)
    return asyncio.run(Service(args).run())


if __name__ == "__main__":
    sys.exit(main())
