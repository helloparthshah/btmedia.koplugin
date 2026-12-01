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

from bumble import avrcp, hci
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
    def __init__(self):
        super().__init__(supported_events=[avrcp.EventId.PLAYBACK_STATUS_CHANGED, avrcp.EventId.TRACK_CHANGED])
        self.keys = []
        self.status = avrcp.PlayStatus.PLAYING

    async def on_key_event(self, key, pressed, data):
        if pressed:
            self.keys.append(key.name)

    async def get_playback_status(self):
        return self.status


class PhoneProtocol(avrcp.Protocol):
    """Bumble's target doesn't answer GetElementAttributes: the phone does."""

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
    has_sink = R.A2DP_SINK_HANDLE in kindle.sdp_service_records
    assert has_sink == audio, "an audio sink only when acting as headphones"

    delegate = PhoneDelegate()
    phone_avrcp = PhoneProtocol(delegate)
    phone_avrcp.listen(phone)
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
    assert s["status"] == "playing", s
    await wait_for(lambda: not remote.state["discoverable"], "pairing mode to time out", 3)
    assert not await window.accept(), "pairing refused once pairing mode ends"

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

    # the phone changes track and pauses: the Kindle follows
    PhoneProtocol.track = {"title": "Gymnopédie No. 1", "artist": "Satie", "album": "", "ms": "185000"}
    phone_avrcp.notify_track_changed(2)
    await wait_for(lambda: remote.state["title"] == "Gymnopédie No. 1", "track change")
    delegate.status = avrcp.PlayStatus.PAUSED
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
    print("REMOTE TEST PASSED (%d state updates)" % len(states))


if __name__ == "__main__":
    for audio in (False, True):
        print("as headphones:" if audio else "as a remote control:")
        asyncio.run(main(audio))
