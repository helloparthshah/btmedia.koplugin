"""
End-to-end test of the Kindle remote against an emulated phone, using
Bumble's emulated controllers on a local link (no Bluetooth hardware).

The phone: an AVRCP target playing "Clair de lune" that answers track info,
play status and notifications, and records the keys it receives.
The Kindle: MediaRemote from daemon/remote.py.

Run: python tests/test_remote.py
"""

import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "daemon"))

import time

from bumble import avrcp, hci, hid
from bumble.controller import Controller
from bumble.core import PhysicalTransport
from bumble.device import Device
from bumble.host import Host
from bumble.keys import MemoryKeyStore
from bumble.link import LocalLink
from bumble.transport.common import AsyncPipeSink

import remote as R

KINDLE, PHONE = "F0:F0:F0:F0:F0:01", "F0:F0:F0:F0:F0:02"


class PhoneDelegate(avrcp.Delegate):
    """android: like Android to a device that isn't its audio output: always
    says "paused" and ignores AVRCP keys but PLAY. The position it reports is
    what the player last saved: `saves="live"` for a player that saves as it
    plays, `"events"` for one that saves only on play/pause/seek."""

    def __init__(self, android=False, saves="live"):
        super().__init__(supported_events=[avrcp.EventId.PLAYBACK_STATUS_CHANGED, avrcp.EventId.TRACK_CHANGED])
        self.keys = []
        self.android = android
        self.saves = saves
        self.status = avrcp.PlayStatus.PLAYING
        self.position, self.since = 0, time.time()
        self.saved = 0

    def set_playing(self, playing):
        self.position = self.now()
        self.since = time.time()
        self.status = avrcp.PlayStatus.PLAYING if playing else avrcp.PlayStatus.PAUSED
        self.saved = self.position

    def seek(self, ms):
        self.position, self.since, self.saved = ms, time.time(), ms

    def now(self):
        if self.status != avrcp.PlayStatus.PLAYING:
            return self.position
        return self.position + int((time.time() - self.since) * 1000)

    def reported_position(self):
        return self.now() if self.saves == "live" else self.saved

    def reported(self):
        return avrcp.PlayStatus.PAUSED if self.android else self.status

    def on_hid(self, pdu):
        # a SendData input report: header, report id, two bytes of key bits
        bits = int.from_bytes(pdu[2:4], "little")
        names = ["play_pause", "next", "previous", "volume_up", "volume_down", "mute", "stop", "play", "pause"]
        for i, name in enumerate(names):
            if bits & (1 << i):
                self.keys.append("HID " + name)
                playing = self.status == avrcp.PlayStatus.PLAYING
                if name == "play_pause":
                    self.set_playing(not playing)
                elif name == "play" and not playing:
                    self.set_playing(True)
                elif name == "pause" and playing:
                    self.set_playing(False)

    async def on_key_event(self, key, pressed, data):
        if pressed:
            self.keys.append(key.name)

    async def get_playback_status(self):
        return self.reported()


class PhoneProtocol(avrcp.Protocol):
    """Bumble's target doesn't answer GetElementAttributes: the phone does."""

    drop = 0
    slow = 0.0
    status_reads = 0
    track = {"title": "Clair de lune", "artist": "Debussy", "album": "Suite bergamasque", "ms": "301000"}

    def _on_command_pdu(self, pdu_id, pdu):
        command = avrcp.Command.from_bytes(pdu_id, pdu)
        if isinstance(command, avrcp.GetElementAttributesCommand):
            label = self.receive_command_state.transaction_label
            A = avrcp.MediaAttributeId
            values = {A.TITLE: self.track["title"], A.ARTIST_NAME: self.track["artist"],
                      A.ALBUM_NAME: self.track["album"], A.PLAYING_TIME: self.track["ms"]}
            attrs = [avrcp.MediaAttribute(attribute_id=i, character_set_id=avrcp.CharacterSetId.UTF_8,
                                          attribute_value=values[i]) for i in command.attribute_ids if i in values]
            self.send_avrcp_response(label, avrcp.avc.ResponseFrame.ResponseCode.IMPLEMENTED_OR_STABLE,
                                     avrcp.GetElementAttributesResponse(attrs))
            self.receive_command_state = None  # as Bumble's own handler does
            return
        if isinstance(command, avrcp.GetPlayStatusCommand):  # with a position
            label = self.receive_command_state.transaction_label
            PhoneProtocol.status_reads += 1
            if PhoneProtocol.drop > 0:  # a lost answer
                PhoneProtocol.drop -= 1
                self.receive_command_state = None
                return
            d = self.delegate
            response = avrcp.GetPlayStatusResponse(song_length=int(self.track["ms"]), song_position=d.reported_position(),
                                                   play_status=d.reported())
            send = lambda: self.send_avrcp_response(label, avrcp.avc.ResponseFrame.ResponseCode.IMPLEMENTED_OR_STABLE, response)
            if PhoneProtocol.slow:  # answers late, like Windows sometimes
                asyncio.get_running_loop().call_later(PhoneProtocol.slow, send)
            else:
                send()
            self.receive_command_state = None
            return
        super()._on_command_pdu(pdu_id, pdu)


def make_device(link, address, name):
    controller = Controller(name, link=link, public_address=address)
    host = Host(controller, AsyncPipeSink(controller))
    device = Device(name=name, address=hci.Address(address), host=host)
    device.keystore = MemoryKeyStore()
    device.classic_enabled = True
    device.le_enabled = False
    return device


async def wait_for(predicate, what, timeout=10):
    for _ in range(int(timeout * 20)):
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out waiting for " + what)


import logging
logging.basicConfig(level=os.environ.get("LOG", "WARNING"))

async def main(audio):
    PhoneProtocol.drop = 0
    PhoneProtocol.track = {"title": "Clair de lune", "artist": "Debussy", "album": "Suite bergamasque", "ms": "301000"}
    link = LocalLink()
    kindle = make_device(link, KINDLE, "Kindle Remote")
    phone = make_device(link, PHONE, "Phone")

    states = []
    remote = R.MediaRemote(kindle, on_change=lambda s: states.append(dict(s)), audio=audio)
    remote.configure()
    await kindle.power_on()
    await remote.start()
    assert remote.state["phase"] == "ready"
    assert kindle.class_of_device == (R.CLASS_OF_DEVICE if audio else R.REMOTE_CLASS_OF_DEVICE)
    # no ERTM on offer (Windows would ask for it on AVRCP; Bumble's channels can't)
    from bumble import l2cap
    assert l2cap.L2CAP_Information_Request.ExtendedFeatures.ENHANCED_RETRANSMISSION_MODE \
        not in kindle.l2cap_channel_manager.extended_features
    has_sink = R.A2DP_SINK_HANDLE in kindle.sdp_service_records
    assert has_sink == audio, "an audio sink only when acting as headphones"

    delegate = PhoneDelegate(android=not audio)
    phone_avrcp = PhoneProtocol(delegate)
    phone_avrcp.listen(phone)
    phone_hid = hid.Host(phone)
    phone_hid.on(phone_hid.EVENT_INTERRUPT_DATA, delegate.on_hid)
    assert (R.HID_HANDLE in kindle.sdp_service_records) == (not audio), "media keys only as a remote"
    await phone.power_on()

    # outside pairing mode an unknown device is disconnected, and can't pair
    stranger = await phone.connect(KINDLE, transport=PhysicalTransport.BR_EDR)
    await wait_for(lambda: remote.state["phase"] == "ready" and stranger.handle not in phone.connections,
                   "unknown device dropped outside pairing mode")
    assert not await remote.is_paired(PHONE)

    # in pairing mode the phone pairs and connects, as it would to headphones
    await remote.set_discoverable(True, seconds=1)
    assert remote.state["discoverable"]
    connection = await phone.connect(KINDLE, transport=PhysicalTransport.BR_EDR)
    # pairing itself isn't emulated by Bumble's controllers: check the rule,
    # then save a key as a completed pairing would
    window = kindle.pairing_config_factory(connection).delegate
    assert await window.accept() and await window.confirm(), "pairing accepted in pairing mode"
    from bumble.keys import PairingKeys
    await kindle.keystore.update(PHONE, PairingKeys(link_key=PairingKeys.Key(value=bytes(16))))
    assert await remote.is_paired(PHONE)
    await wait_for(lambda: remote.state["phase"] == "connected", "connection")
    await wait_for(lambda: remote.state["control"], "media control (the Kindle opens AVRCP itself)")
    await wait_for(lambda: remote.state["title"] == "Clair de lune", "track info")
    s = remote.snapshot()
    assert s["artist"] == "Debussy" and s["album"] == "Suite bergamasque" and s["duration_ms"] == 301000, s
    await wait_for(lambda: not remote.state["discoverable"], "pairing mode to time out", 3)
    assert not await window.accept(), "pairing refused once pairing mode ends"

    if audio:
        assert s["status"] == "playing", s
        # play/pause toggles on the current state
        assert await remote.command("play_pause") == ""
        await wait_for(lambda: "PAUSE" in delegate.keys, "PAUSE key")
        assert remote.state["status"] == "paused"
        assert await remote.command("play_pause") == ""
        await wait_for(lambda: "PLAY" in delegate.keys, "PLAY key")
        await remote.command("next"); await remote.command("previous")
        await wait_for(lambda: "FORWARD" in delegate.keys and "BACKWARD" in delegate.keys, "next/previous keys")
        # without absolute volume, volume goes as key presses
        await remote.command("volume_up")
        await wait_for(lambda: "VOLUME_UP" in delegate.keys, "VOLUME_UP key")
    else:
        # the Kindle opened the HID channels itself (a real phone does it after pairing)
        await wait_for(lambda: remote.keys.ready, "media keys")
        # the phone says "paused", but the position moves: it's playing
        await wait_for(lambda: remote.state["status"] == "playing", "playing worked out from the position", 8)
        assert await remote.command("play_pause") == ""
        await wait_for(lambda: "HID play_pause" in delegate.keys, "HID play/pause")
        assert remote.state["status"] == "paused" and delegate.status == avrcp.PlayStatus.PAUSED
        await asyncio.sleep(4)
        assert remote.state["status"] == "paused", "stays paused: the position stopped"
        assert await remote.command("pause") == "" and delegate.keys.count("HID play_pause") == 1, "already paused"
        assert await remote.command("play_pause") == ""
        assert delegate.status == avrcp.PlayStatus.PLAYING or await asyncio.sleep(0.5) is None
        await asyncio.sleep(4)
        assert remote.state["status"] == "playing", remote.state["status"]
        for k in ("next", "previous", "volume_up", "volume_down"):
            assert await remote.command(k) == ""
        await wait_for(lambda: all("HID " + k in delegate.keys for k in ("next", "previous", "volume_up")), "HID keys")
        assert not [k for k in delegate.keys if not k.startswith("HID")], "no AVRCP keys (Android ignores them)"
        # changes on the phone with no notification at all are still seen quickly
        PhoneProtocol.track = {"title": "Spiegel im Spiegel", "artist": "Pärt", "album": "", "ms": "562000"}
        delegate.set_playing(True); delegate.position, delegate.since = 0, time.time()
        t0 = time.time()
        await wait_for(lambda: remote.state["title"] == "Spiegel im Spiegel", "silent song change", 4)
        delegate.set_playing(False)
        await wait_for(lambda: remote.state["status"] == "paused", "silent pause", 6)
        print("  silent song change + pause seen in %.1f s" % (time.time() - t0))
        delegate.set_playing(True)
        await wait_for(lambda: remote.state["status"] == "playing", "silent play", 4)
        # the phone loses answers: requests time out, then everything carries on
        PhoneProtocol.drop = 3
        await wait_for(lambda: PhoneProtocol.drop == 0, "answers dropped", 15)
        delegate.set_playing(False)
        await wait_for(lambda: remote.state["status"] == "paused", "polling recovers after lost answers", 10)
        n = len(delegate.keys)
        assert await remote.command("next") == "" and len(delegate.keys) == n + 1, "keys still work"
        delegate.set_playing(True)

    # the phone changes track and pauses: the Kindle follows
    PhoneProtocol.track = {"title": "Gymnopédie No. 1", "artist": "Satie", "album": "", "ms": "185000"}
    phone_avrcp.notify_track_changed(2)
    await wait_for(lambda: remote.state["title"] == "Gymnopédie No. 1", "track change")
    delegate.set_playing(False)
    phone_avrcp.notify_playback_status_changed(avrcp.PlayStatus.PAUSED)
    await wait_for(lambda: remote.state["status"] == "paused", "status change")

    # unknown command, and disconnecting resets the state
    assert "Unknown" in await remote.command("eject")
    await connection.disconnect()
    await wait_for(lambda: remote.state["phase"] == "ready" and not remote.state["title"], "disconnect")
    assert await remote.command("play") == "Not connected to a player."

    # a paired phone reconnects outside pairing mode
    assert not remote.state["discoverable"]
    again = await phone.connect(KINDLE, transport=PhysicalTransport.BR_EDR)
    await wait_for(lambda: remote.state["control"], "paired phone reconnects")
    await asyncio.sleep(1)
    assert remote.state["phase"] == "connected", "a paired device stays connected"
    if not audio:
        await wait_for(lambda: remote.keys.ready, "media keys after reconnecting")
        n = len(delegate.keys)
        await remote.command("next")
        await wait_for(lambda: len(delegate.keys) > n and delegate.keys[-1] == "HID next", "keys work again")
    print("REMOTE TEST PASSED (%d state updates)" % len(states))


PHONE_CLASS = 0x5A020C  # Phone / smartphone


async def event_saving_phone():
    """An Android phone whose player saves its position only on play, pause and
    seek (the position Android reports stands still while it plays)."""
    PhoneProtocol.drop = 0
    PhoneProtocol.track = {"title": "Taras", "artist": "Jasmine Sandlas", "album": "", "ms": "166000"}
    link = LocalLink()
    kindle = make_device(link, KINDLE, "Kindle Remote")
    phone = make_device(link, PHONE, "Phone")
    remote = R.MediaRemote(kindle)
    remote.configure()
    await kindle.power_on()
    await remote.start()
    delegate = PhoneDelegate(android=True, saves="events")
    delegate.seek(20000)
    phone_avrcp = PhoneProtocol(delegate)
    phone_avrcp.listen(phone)
    phone_hid = hid.Host(phone)
    phone_hid.on(phone_hid.EVENT_INTERRUPT_DATA, delegate.on_hid)
    await phone.power_on()
    from bumble.keys import PairingKeys
    await kindle.keystore.update(PHONE, PairingKeys(link_key=PairingKeys.Key(value=bytes(16))))
    remote.peer_class[PHONE] = PHONE_CLASS  # (Bumble's emulated link sends class 0)
    await phone.connect(KINDLE, transport=PhysicalTransport.BR_EDR)
    await wait_for(lambda: remote.state["control"] and remote.keys.ready, "connected with media keys")
    assert remote.is_phone()
    await wait_for(lambda: remote.state["title"] == "Taras", "track")

    # it's playing, but nothing says so yet: Play on the Kindle is a Play key,
    # so the phone keeps playing (a toggle would have paused it)
    await asyncio.sleep(1.5)
    assert await remote.command("play_pause") == ""
    assert delegate.keys[-1] == "HID play" and delegate.status == avrcp.PlayStatus.PLAYING
    assert remote.state["status"] == "playing"

    # the reported position stands still while playing: no false pause, and
    # the clock keeps going
    start = remote.snapshot()["position_ms"]
    await asyncio.sleep(6)
    s = remote.snapshot()
    assert s["status"] == "playing", "standing still isn't a pause with this player"
    assert 5000 <= s["position_ms"] - start <= 7500, (start, s["position_ms"])

    # paused on the phone: it saves its place, which matches the time played
    delegate.set_playing(False)
    await wait_for(lambda: remote.state["status"] == "paused", "pause on the phone", 4)
    assert abs(remote.snapshot()["position_ms"] - delegate.now()) < 1500, "position follows the pause"

    # a seek on the phone while playing: a new place, still playing
    assert await remote.command("play_pause") == "" and delegate.keys[-1] == "HID play"
    await asyncio.sleep(3.5)
    delegate.seek(100000)
    await wait_for(lambda: abs(remote.snapshot()["position_ms"] - 100000) < 2000, "seek followed", 4)
    assert remote.state["status"] == "playing", "a seek isn't a pause"

    # the screen got it wrong (says paused, it's playing): ⏯ sends Play, which
    # the phone ignores as it's playing already, and the screen is right again
    remote.state["status"] = "paused"
    assert await remote.command("play_pause") == ""
    assert delegate.keys[-1] == "HID play" and delegate.status == avrcp.PlayStatus.PLAYING
    assert remote.state["status"] == "playing"
    # ...and ⏸ always pauses
    assert await remote.command("play_pause") == ""
    assert delegate.keys[-1] == "HID pause" and delegate.status == avrcp.PlayStatus.PAUSED
    print("EVENT-SAVING PHONE TEST PASSED")


async def two_devices():
    """One device at a time: a second is turned away, except in pairing mode,
    where it takes over (and the first is let go)."""
    PhoneProtocol.drop = 0
    PhoneProtocol.track = {"title": "Clair de lune", "artist": "Debussy", "album": "", "ms": "301000"}
    PC = "F0:F0:F0:F0:F0:03"
    link = LocalLink()
    kindle = make_device(link, KINDLE, "Kindle Remote")
    remote = R.MediaRemote(kindle)
    remote.configure()
    await kindle.power_on()
    await remote.start()
    from bumble.keys import PairingKeys
    devices = {}
    for address, name in ((PHONE, "Phone"), (PC, "PC")):
        dev = make_device(link, address, name)
        delegate = PhoneDelegate()
        proto = PhoneProtocol(delegate)
        proto.listen(dev)
        host = hid.Host(dev)
        host.on(host.EVENT_INTERRUPT_DATA, delegate.on_hid)
        await dev.power_on()
        await kindle.keystore.update(address, PairingKeys(link_key=PairingKeys.Key(value=bytes(16))))
        devices[name] = (dev, delegate)

    phone, phone_keys = devices["Phone"]
    pc, pc_keys = devices["PC"]
    await phone.connect(KINDLE, transport=PhysicalTransport.BR_EDR)
    await wait_for(lambda: remote.state["control"] and remote.keys.ready, "phone connected")

    # the PC wakes up and reconnects by itself: turned away, the phone stays
    await pc.connect(KINDLE, transport=PhysicalTransport.BR_EDR)
    await wait_for(lambda: len(pc.connections) == 0, "PC turned away")
    await asyncio.sleep(1.5)
    assert remote.state["phase"] == "connected" and remote.state["peer"]["address"].startswith(PHONE)
    assert remote.state["control"] and remote.keys.ready, "the phone's session untouched"
    assert await remote.command("next") == ""
    await wait_for(lambda: "HID next" in phone_keys.keys, "keys still go to the phone")
    assert "HID next" not in pc_keys.keys

    # in pairing mode the PC takes over: the phone is let go
    await remote.set_discoverable(True, 30)
    await pc.connect(KINDLE, transport=PhysicalTransport.BR_EDR)
    await wait_for(lambda: len(phone.connections) == 0, "phone let go")
    await wait_for(lambda: remote.state["control"] and remote.keys.ready
                   and remote.state["peer"]["address"].startswith(PC), "PC took over", 15)
    assert remote.state["title"] == "Clair de lune"
    n = len(pc_keys.keys)
    assert await remote.command("previous") == ""
    await wait_for(lambda: len(pc_keys.keys) > n and pc_keys.keys[-1] == "HID previous", "keys go to the PC now")
    print("TWO DEVICES TEST PASSED")


async def honest_slow_computer():
    """A computer that says when it's playing (like Windows), answering slowly:
    it gets notifications, and few polls."""
    PhoneProtocol.drop, PhoneProtocol.slow = 0, 0.0
    PhoneProtocol.track = {"title": "Clair de lune", "artist": "Debussy", "album": "", "ms": "301000"}
    link = LocalLink()
    kindle = make_device(link, KINDLE, "Kindle Remote")
    pc = make_device(link, PHONE, "PC")
    remote = R.MediaRemote(kindle)
    remote.configure()
    await kindle.power_on()
    await remote.start()
    delegate = PhoneDelegate(android=False)
    proto = PhoneProtocol(delegate)
    proto.listen(pc)
    host = hid.Host(pc)
    host.on(host.EVENT_INTERRUPT_DATA, delegate.on_hid)
    await pc.power_on()
    from bumble.keys import PairingKeys
    await kindle.keystore.update(PHONE, PairingKeys(link_key=PairingKeys.Key(value=bytes(16))))
    await pc.connect(KINDLE, transport=PhysicalTransport.BR_EDR)
    await wait_for(lambda: remote.state["control"] and remote.state["title"] == "Clair de lune", "connected")
    await wait_for(lambda: remote.honest, "seen to report its state")
    await asyncio.sleep(2)

    # slow answers: few reads, and the buttons don't wait for them
    PhoneProtocol.slow, PhoneProtocol.status_reads = 2.0, 0
    await asyncio.sleep(10)
    # (this one sends no position notifications: re-synced every 2 s, not 1 s,
    # and never more than one question waiting)
    assert PhoneProtocol.status_reads <= 4, ("polled too often", PhoneProtocol.status_reads)
    t = time.time()
    assert await remote.command("next") == ""
    assert time.time() - t < 0.5, "a key doesn't wait for slow answers"

    # paused on the computer while a (slow) question is out: the notification
    # says so at once, and the late "playing" answer doesn't undo it
    while remote.io.locked():  # (so the question really goes out before the pause)
        await asyncio.sleep(0.02)
    asked = asyncio.ensure_future(remote._read_play_status())
    await asyncio.sleep(0.2)
    assert remote.io.locked(), "question out"
    delegate.set_playing(False)
    t = time.time()
    proto.notify_playback_status_changed(avrcp.PlayStatus.PAUSED)
    await wait_for(lambda: remote.state["status"] == "paused", "pause notified", 3)
    print("  pause shown after %.1f s" % (time.time() - t))
    await wait_for(asked.done, "the late answer", 8)
    assert remote.state["status"] == "paused", "a late answer didn't undo the pause"
    # the next (slow) answer puts the place right
    await wait_for(lambda: abs(remote.snapshot()["position_ms"] - delegate.now()) < 1000, "place corrected", 6)
    here = remote.snapshot()["position_ms"]
    await asyncio.sleep(2)
    assert remote.snapshot()["position_ms"] == here, "the clock stops while paused"
    delegate.set_playing(True)
    proto.notify_playback_status_changed(avrcp.PlayStatus.PLAYING)
    await wait_for(lambda: remote.state["status"] == "playing", "play notified", 3)
    PhoneProtocol.slow = 0.0
    print("HONEST SLOW COMPUTER TEST PASSED")


if __name__ == "__main__":
    for audio in (False, True):
        print("as headphones:" if audio else "as a remote control:")
        asyncio.run(main(audio))
    print("an Android phone whose player saves its place only on events:")
    asyncio.run(event_saving_phone())
    print("two devices:")
    asyncio.run(two_devices())
    print("a computer that reports its state, slowly:")
    asyncio.run(honest_slow_computer())
