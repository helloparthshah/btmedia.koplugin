"""
An emulated phone playing music, on Bumble's emulated link: lets the plugin
and daemon be tried without Bluetooth hardware (`main.py --demo`), and is used
by the tests.
"""

from __future__ import annotations

import asyncio
import time

from bumble import avc, avrcp, hci, hid
from bumble.controller import Controller
from bumble.core import PhysicalTransport
from bumble.device import Device
from bumble.host import Host
from bumble.keys import MemoryKeyStore
from bumble.link import LocalLink
from bumble.transport.common import AsyncPipeSink

KINDLE, PHONE = "F0:F0:F0:F0:F0:01", "F0:F0:F0:F0:F0:02"
KEY = avc.PassThroughFrame.OperationId

PLAYLIST = [
    ("Clair de lune", "Claude Debussy", "Suite bergamasque", 301000),
    ("Gymnopédie No. 1", "Erik Satie", "Gymnopédies", 185000),
    ("Spiegel im Spiegel", "Arvo Pärt", "Alina", 562000),
]


def emulated_device(link: LocalLink, address: str, name: str) -> Device:
    controller = Controller(name, link=link, public_address=address)
    device = Device(name=name, address=hci.Address(address), host=Host(controller, AsyncPipeSink(controller)))
    device.keystore = MemoryKeyStore()
    device.classic_enabled = True
    device.le_enabled = False
    return device


class PhoneDelegate(avrcp.Delegate):
    def __init__(self, phone: "Phone") -> None:
        super().__init__(supported_events=[avrcp.EventId.PLAYBACK_STATUS_CHANGED, avrcp.EventId.TRACK_CHANGED])
        self.phone = phone

    async def on_key_event(self, key, pressed, data):
        if pressed:
            self.phone.on_key(key)

    async def get_playback_status(self):
        return avrcp.PlayStatus.PLAYING if self.phone.playing else avrcp.PlayStatus.PAUSED


class PhoneProtocol(avrcp.Protocol):
    """Bumble's target side doesn't answer track info: the phone adds that."""

    def __init__(self, phone: "Phone") -> None:
        super().__init__(PhoneDelegate(phone))
        self.phone = phone

    def _on_command_pdu(self, pdu_id, pdu):
        command = avrcp.Command.from_bytes(pdu_id, pdu)
        if isinstance(command, avrcp.GetElementAttributesCommand):
            label = self.receive_command_state.transaction_label
            title, artist, album, ms = self.phone.track
            A = avrcp.MediaAttributeId
            values = {A.TITLE: title, A.ARTIST_NAME: artist, A.ALBUM_NAME: album, A.PLAYING_TIME: str(ms)}
            attrs = [
                avrcp.MediaAttribute(attribute_id=i, character_set_id=avrcp.CharacterSetId.UTF_8, attribute_value=values[i])
                for i in command.attribute_ids if i in values
            ]
            self.send_avrcp_response(label, avc.ResponseFrame.ResponseCode.IMPLEMENTED_OR_STABLE,
                                     avrcp.GetElementAttributesResponse(attrs))
            self.receive_command_state = None  # as Bumble's own handler does
            return
        if isinstance(command, avrcp.GetPlayStatusCommand):  # Bumble's has no position
            label = self.receive_command_state.transaction_label
            self.send_avrcp_response(label, avc.ResponseFrame.ResponseCode.IMPLEMENTED_OR_STABLE,
                                     avrcp.GetPlayStatusResponse(
                                         song_length=self.phone.track[3], song_position=self.phone.position(),
                                         play_status=avrcp.PlayStatus.PLAYING if self.phone.playing else avrcp.PlayStatus.PAUSED))
            self.receive_command_state = None
            return
        super()._on_command_pdu(pdu_id, pdu)


class Phone:
    """Plays the playlist; keys from the Kindle change what it does."""

    def __init__(self, link: LocalLink) -> None:
        self.device = emulated_device(link, PHONE, "Demo phone")
        self.avrcp = PhoneProtocol(self)
        self.hid = hid.Host(self.device)  # media keys from the Kindle
        self.hid.on(self.hid.EVENT_INTERRUPT_DATA, self.on_hid)
        self.index = 0
        self.playing = True
        self.keys: list[str] = []
        self.offset, self.since = 83000, time.time()  # into the track

    def position(self) -> int:
        ms = self.offset + (int((time.time() - self.since) * 1000) if self.playing else 0)
        return min(ms, self.track[3])

    @property
    def track(self):
        return PLAYLIST[self.index % len(PLAYLIST)]

    async def start(self) -> None:
        self.avrcp.listen(self.device)
        await self.device.power_on()

    async def connect(self, address: str = KINDLE):
        """Connects to the Kindle (during its pairing mode: Bumble's emulated
        controllers don't do classic pairing itself)."""
        return await self.device.connect(address, transport=PhysicalTransport.BR_EDR)

    def on_hid(self, pdu: bytes) -> None:
        bits = int.from_bytes(pdu[2:4], "little")  # (bits as in hidkeys.KEYS)
        if bits & 1:
            self.on_key(KEY.PAUSE if self.playing else KEY.PLAY)
        if bits & (1 << 7) and not self.playing:
            self.on_key(KEY.PLAY)
        if bits & (1 << 8) and self.playing:
            self.on_key(KEY.PAUSE)
        if bits & 2:
            self.on_key(KEY.FORWARD)
        if bits & 4:
            self.on_key(KEY.BACKWARD)

    def on_key(self, key) -> None:
        self.keys.append(key.name)
        if key in (KEY.PLAY, KEY.PAUSE):
            self.offset, self.since = self.position(), time.time()
            self.playing = key == KEY.PLAY
            self.avrcp.notify_playback_status_changed(
                avrcp.PlayStatus.PLAYING if self.playing else avrcp.PlayStatus.PAUSED)
        elif key in (KEY.FORWARD, KEY.BACKWARD):
            self.index += 1 if key == KEY.FORWARD else -1
            self.offset, self.since = 0, time.time()
            self.avrcp.notify_track_changed(self.index)
