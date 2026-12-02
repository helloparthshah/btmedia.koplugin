"""
The Kindle as Bluetooth headphones that also act as a remote control.

To a phone or PC the Kindle looks like a pair of headphones: an A2DP sink
(the audio it receives is thrown away) and an AVRCP controller. AVRCP is how
car stereos and headphones control playback and show the song: it lets us

  * send play / pause / next / previous key presses,
  * read the title, artist, album and length of the current track,
  * be told when the track or the play state changes,
  * change the volume (headphone-style "absolute volume", or volume keys).

Everything here talks to a Bumble `Device`, so it runs the same against the
Kindle's real Bluetooth chip or against Bumble's emulated controllers in tests.
"""

from __future__ import annotations

import asyncio
import logging
import time

from bumble import a2dp, avc, avdtp, avrcp, core, hci, l2cap, pairing
from bumble.device import Connection, Device

from hidkeys import HID_HANDLE, MediaKeys, sdp_record as hid_sdp_record

log = logging.getLogger("btmedia.remote")

# Class of device: Audio/Video, Headphones (major 0x04, minor 0x06), with the
# Audio + Rendering service bits, so phones and PCs offer it as headphones.
CLASS_OF_DEVICE = 0x240418
# Without the audio connection: Peripheral, Remote control (major 0x05, minor 0x03)
REMOTE_CLASS_OF_DEVICE = 0x00050C

A2DP_SINK_HANDLE = 0x00010001
AVRCP_CONTROLLER_HANDLE = 0x00010002
AVRCP_TARGET_HANDLE = 0x00010003

KEY = avc.PassThroughFrame.OperationId
ATTRS = [
    avrcp.MediaAttributeId.TITLE,
    avrcp.MediaAttributeId.ARTIST_NAME,
    avrcp.MediaAttributeId.ALBUM_NAME,
    avrcp.MediaAttributeId.PLAYING_TIME,
]
PLAY_STATUS = {
    avrcp.PlayStatus.STOPPED: "stopped",
    avrcp.PlayStatus.PLAYING: "playing",
    avrcp.PlayStatus.PAUSED: "paused",
    avrcp.PlayStatus.FWD_SEEK: "playing",
    avrcp.PlayStatus.REV_SEEK: "playing",
}
VOLUME_STEP = 8  # of 127


def sbc_capabilities() -> avdtp.MediaCodecCapabilities:
    """What audio we say we accept: every SBC mode (we never decode it)."""
    return avdtp.MediaCodecCapabilities(
        media_type=avdtp.AVDTP_AUDIO_MEDIA_TYPE,
        media_codec_type=a2dp.A2DP_SBC_CODEC_TYPE,
        media_codec_information=a2dp.SbcMediaCodecInformation(
            sampling_frequency=a2dp.SbcMediaCodecInformation.SamplingFrequency.SF_48000
            | a2dp.SbcMediaCodecInformation.SamplingFrequency.SF_44100
            | a2dp.SbcMediaCodecInformation.SamplingFrequency.SF_32000
            | a2dp.SbcMediaCodecInformation.SamplingFrequency.SF_16000,
            channel_mode=a2dp.SbcMediaCodecInformation.ChannelMode.MONO
            | a2dp.SbcMediaCodecInformation.ChannelMode.DUAL_CHANNEL
            | a2dp.SbcMediaCodecInformation.ChannelMode.STEREO
            | a2dp.SbcMediaCodecInformation.ChannelMode.JOINT_STEREO,
            block_length=a2dp.SbcMediaCodecInformation.BlockLength.BL_4
            | a2dp.SbcMediaCodecInformation.BlockLength.BL_8
            | a2dp.SbcMediaCodecInformation.BlockLength.BL_12
            | a2dp.SbcMediaCodecInformation.BlockLength.BL_16,
            subbands=a2dp.SbcMediaCodecInformation.Subbands.S_4
            | a2dp.SbcMediaCodecInformation.Subbands.S_8,
            allocation_method=a2dp.SbcMediaCodecInformation.AllocationMethod.LOUDNESS
            | a2dp.SbcMediaCodecInformation.AllocationMethod.SNR,
            minimum_bitpool_value=2,
            maximum_bitpool_value=53,
        ),
    )


def sdp_records(audio: bool = True) -> dict:
    """AVRCP controller (to control the player), and with `audio` also an A2DP
    sink + AVRCP target (category 2, "amplifier": absolute volume)."""
    if not audio:
        # a plain remote: AVRCP for the song, HID media keys for the buttons
        return {
            AVRCP_CONTROLLER_HANDLE: avrcp.ControllerServiceSdpRecord(
                AVRCP_CONTROLLER_HANDLE
            ).to_service_attributes(),
            HID_HANDLE: hid_sdp_record(),
        }
    return {
        A2DP_SINK_HANDLE: a2dp.make_audio_sink_service_sdp_records(A2DP_SINK_HANDLE),
        AVRCP_CONTROLLER_HANDLE: avrcp.ControllerServiceSdpRecord(
            AVRCP_CONTROLLER_HANDLE
        ).to_service_attributes(),
        AVRCP_TARGET_HANDLE: avrcp.TargetServiceSdpRecord(
            AVRCP_TARGET_HANDLE,
            supported_features=avrcp.TargetFeatures.CATEGORY_2,
        ).to_service_attributes(),
    }


class PairingWindow(pairing.PairingDelegate):
    """Headphone-style "just works" pairing (no PIN), but only while pairing
    mode is on: at other times new pairings are refused."""

    def __init__(self, remote: "MediaRemote") -> None:
        super().__init__(io_capability=pairing.PairingDelegate.NO_OUTPUT_NO_INPUT)
        self.remote = remote

    async def accept(self) -> bool:
        ok = bool(self.remote.state["discoverable"])
        if not ok:
            log.info("pairing refused: not in pairing mode")
        return ok

    async def confirm(self, auto: bool = False) -> bool:
        return await self.accept()


class VolumeDelegate(avrcp.Delegate):
    """Our AVRCP target side: the phone tells us its volume (absolute volume)."""

    def __init__(self, remote: "MediaRemote") -> None:
        super().__init__(supported_events=[avrcp.EventId.VOLUME_CHANGED])
        self.remote = remote
        self.volume = 64

    async def set_absolute_volume(self, volume: int) -> None:
        self.volume = volume
        self.remote.state["volume"] = volume
        self.remote.changed()

    async def get_absolute_volume(self) -> int:
        return self.volume


class MediaRemote:
    """Owns the Bluetooth session with one phone/PC at a time and keeps a
    plain-dict `state` the KOReader plugin shows."""

    def __init__(self, device: Device, on_change=None, audio: bool = False) -> None:
        """audio: also act as headphones (A2DP). Phones then treat the Kindle as
        an audio device and Android moves its sound to it when a key is
        pressed; without it the Kindle is a plain AVRCP remote."""
        self.device = device
        self.audio = audio
        self.on_change = on_change
        self.connection: Connection | None = None
        self.avrcp_started = False
        self.tasks: list[asyncio.Task] = []
        self.delegate = VolumeDelegate(self)
        self.avrcp = avrcp.Protocol(self.delegate)
        # Bumble can't take AVRCP requests interleaved: one at a time
        self.io = asyncio.Lock()
        self.keys: MediaKeys | None = None  # HID media keys (remote mode)
        # Android reports "paused" to anything that isn't its audio device:
        # whether the position moves tells us instead
        # The player's position as the phone reports it. Android sends the
        # value the player last saved, not a live one: some players save it
        # every second or so while playing, others only on pause/seek/song
        # change. `ticks` learns which (see _on_position).
        self.raw: int | None = None
        self.raw_at = 0.0
        self.ticks: list[float] = []   # gaps between saves that kept pace with time
        self.in_a_row = 0
        self.hold_until = 0.0  # shows a pressed play/pause until then
        # A device that has said "playing" tells the truth (Android never does
        # to a plain remote): it gets notifications and slow polls instead
        self.honest = False
        self.notified: set[str] = set()  # the notifications it does send
        self.news = 0  # counts play/pause changes we heard of or made
        self.peer_class: dict[str, int] = {}  # Bluetooth class of device, by address
        self.keys_retry_at = 0.0
        self.state = {
            "phase": "starting",      # starting | ready | connecting | connected | error
            "discoverable": False,
            "peer": None,             # { "name", "address" }
            "control": False,         # AVRCP (play/pause, track info) available
            "status": "unknown",      # playing | paused | stopped | unknown
            "title": "", "artist": "", "album": "",
            "duration_ms": 0, "position_ms": 0, "position_at": 0.0,
            "volume": None,
            "message": "",
        }

    # -- setup ------------------------------------------------------------------

    def configure(self) -> None:
        """Call before power_on: classic, headphones, SDP records, servers."""
        d = self.device
        d.classic_enabled = True
        d.le_enabled = False
        d.classic_ssp_enabled = True
        d.classic_sc_enabled = True
        d.class_of_device = CLASS_OF_DEVICE if self.audio else REMOTE_CLASS_OF_DEVICE
        # Bumble advertises "enhanced retransmission" L2CAP by default but its
        # channels only take the basic mode: Windows then asks for it on AVRCP
        # and Bumble drops the channel ("mode mismatch"). Offer basic only.
        F = l2cap.L2CAP_Information_Request.ExtendedFeatures
        d.l2cap_channel_manager.extended_features = {F.FIXED_CHANNELS}
        d.sdp_service_records = sdp_records(self.audio)
        d.pairing_config_factory = lambda connection: pairing.PairingConfig(
            sc=True, mitm=False, bonding=True, delegate=PairingWindow(self)
        )
        if self.audio:
            listener = avdtp.Listener.for_device(d)
            listener.on(listener.EVENT_CONNECTION, self._on_avdtp_server)
        else:
            self.keys = MediaKeys(d)
        d.host.on("connection_request", self._on_connection_request)
        self.avrcp.listen(d)
        self.avrcp.on(self.avrcp.EVENT_START, self._on_avrcp_start)
        self.avrcp.on(self.avrcp.EVENT_STOP, self._on_avrcp_stop)
        d.on(d.EVENT_CONNECTION, self._on_connection)

    def _on_connection_request(self, address, class_of_device, _link_type) -> None:
        if class_of_device:  # (0: not given)
            self.peer_class[str(address).split("/")[0]] = class_of_device

    def is_phone(self) -> bool:
        """A phone (class of device: major class 2), as opposed to a computer."""
        peer = self.state.get("peer") or {}
        cod = self.peer_class.get((peer.get("address") or "").split("/")[0], 0)
        return (cod >> 8) & 0x1F == 0x02

    async def start(self) -> None:
        """After power_on: wait for a phone/PC (connectable, not discoverable)."""
        await self.device.set_connectable(True)
        self.state["phase"] = "ready"
        self.changed()

    # -- state ------------------------------------------------------------------

    def changed(self) -> None:
        if self.on_change:
            self.on_change(self.state)

    def snapshot(self) -> dict:
        s = dict(self.state)
        # the position moves on by itself while playing
        if s["status"] == "playing" and s["position_at"]:
            s["position_ms"] = min(
                s["duration_ms"] or 10**12,
                s["position_ms"] + int((time.time() - s["position_at"]) * 1000),
            )
        return s

    # -- connections --------------------------------------------------------------

    async def is_paired(self, address) -> bool:
        keystore = self.device.keystore
        if keystore is None:
            return False
        name = str(address).split("/")[0]
        for key, _ in await keystore.get_all():
            if key.split("/")[0] == name:
                return True
        return False

    def _on_connection(self, connection: Connection) -> None:
        if connection.transport != core.PhysicalTransport.BR_EDR:
            return
        previous = self.connection
        if previous is not None and previous is not connection:
            # one device at a time (Bumble serves one AVRCP session): a new one
            # takes over only in pairing mode, else it's turned away (a paired
            # PC reconnects to its "keyboard" by itself whenever it wakes)
            if not self.state["discoverable"]:
                log.info("%s connected while %s is in use: turned away",
                         connection.peer_address, previous.peer_address)
                asyncio.ensure_future(self._drop(connection))
                return
            log.info("%s takes over from %s (pairing mode)", connection.peer_address, previous.peer_address)
            self._end_session()
        elif not self.state["discoverable"]:
            # outside pairing mode only paired devices may stay connected
            self._spawn(self._check_known(connection))
        log.info("connection from %s", connection.peer_address)
        self.connection = connection
        if self.keys:
            self.keys.current = connection
        self.state["phase"] = "connected"
        self.state["peer"] = {"address": str(connection.peer_address), "name": ""}
        self.state["message"] = ""
        self.changed()
        connection.on(connection.EVENT_DISCONNECTION, lambda reason: self._on_disconnection(connection))
        self._spawn(self._after_connect(connection, previous))

    async def _drop(self, connection: Connection) -> None:
        try:
            await connection.disconnect()
        except Exception:  # noqa: BLE001
            pass

    def _end_session(self) -> None:
        """Forgets the current device's session (tasks, AVRCP, track)."""
        self._cancel_tasks()
        self.avrcp_started = False
        self.raw, self.ticks, self.in_a_row = None, [], 0
        self.honest, self.notified = False, set()
        self.state.update(control=False, status="unknown", title="", artist="", album="",
                          duration_ms=0, position_ms=0, position_at=0.0)

    async def _check_known(self, connection: Connection) -> None:
        if not await self.is_paired(connection.peer_address):
            log.info("unknown device %s outside pairing mode: disconnecting", connection.peer_address)
            try:
                await connection.disconnect()
            except Exception:  # noqa: BLE001
                pass

    def _on_disconnection(self, connection: Connection) -> None:
        if connection is not self.connection:
            return
        log.info("disconnected")
        self.connection = None
        self._end_session()
        self.state.update(phase="ready", peer=None)
        self.changed()

    async def _after_connect(self, connection: Connection, previous: Connection | None = None) -> None:
        if previous is not None:
            # the old device goes first: its AVRCP session must be closed before
            # the new one can open (Bumble refuses a second)
            await self._drop(previous)
            for _ in range(50):
                if self.avrcp.avctp_protocol is None:
                    break
                await asyncio.sleep(0.1)
            self.avrcp_started = False
        try:
            name = await self.device.request_remote_name(connection)
            if self.state["peer"]:
                self.state["peer"]["name"] = name
                self.changed()
        except Exception as e:  # noqa: BLE001 - names are optional
            log.debug("remote name: %s", e)
        # phones usually open AVRCP themselves once audio is set up; if not, we do
        # (as a plain remote nothing else will open it, so don't wait long)
        await asyncio.sleep(3 if self.audio else 1)
        if self.keys and connection is self.connection and not self.keys.ready:
            await asyncio.sleep(1)  # a host that just paired opens them itself
            if connection is self.connection and not self.keys.ready:
                await self.keys.open(connection)
        if connection is self.connection and not self.avrcp_started:
            try:
                await self.avrcp.connect(connection)
            except Exception as e:  # noqa: BLE001
                log.warning("AVRCP connect failed: %s", e)
                self.state["message"] = "Connected, but it doesn't offer media control."
                self.changed()

    async def connect_to(self, address: str) -> bool:
        """Reconnect to a paired phone/PC (it must be nearby with Bluetooth on).
        One device at a time: a different one connected now is let go first."""
        if self.connection is not None:
            if str(self.connection.peer_address).split("/")[0] == address.split("/")[0]:
                return True
            await self._drop(self.connection)
        self.state["phase"] = "connecting"
        self.state["message"] = ""
        self.changed()
        try:
            connection = await self.device.connect(
                address, transport=core.PhysicalTransport.BR_EDR, timeout=15
            )
            await connection.authenticate()
            await connection.encrypt()
            # open the audio signalling channel so the phone treats us as headphones
            if not self.audio:
                return True
            try:
                server = await avdtp.Protocol.connect(connection)
                server.add_sink(sbc_capabilities())
            except Exception as e:  # noqa: BLE001 - control can work without it
                log.info("AVDTP connect: %s", e)
            return True
        except Exception as e:  # noqa: BLE001
            log.info("reconnect to %s failed: %s", address, e)
            if not self.connection:
                self.state["phase"] = "ready"
                self.state["message"] = "Couldn't reach it. Is its Bluetooth on?"
                self.changed()
            return False

    async def set_discoverable(self, on: bool, seconds: int = 120) -> None:
        """Pairing mode: shows up as 'Kindle Remote' in Bluetooth settings."""
        await self.device.set_discoverable(on)
        self.state["discoverable"] = on
        self.changed()
        if on:
            async def later():
                await asyncio.sleep(seconds)
                if self.state["discoverable"]:
                    await self.set_discoverable(False)
            self._spawn(later())

    async def disconnect(self) -> None:
        if self.connection:
            await self.connection.disconnect()

    # -- audio (accepted and dropped) -------------------------------------------

    def _on_avdtp_server(self, server: avdtp.Protocol) -> None:
        log.info("audio channel opened")
        sink = server.add_sink(sbc_capabilities())
        sink.on("rtp_packet", lambda packet: None)

    # -- control ----------------------------------------------------------------

    def _on_avrcp_start(self) -> None:
        log.info("media control ready")
        self.avrcp_started = True
        self.state["control"] = True
        self.state["message"] = ""
        self.changed()
        self._spawn(self._session())

    async def _session(self) -> None:
        """Reads the track and starts polling. Notifications too as headphones,
        or once a device has shown it reports its state (see _on_position).
        Android to a plain remote says "paused" whatever happens: only fast
        polls tell anything there."""
        await self._refresh()
        if self.audio:
            await self._notifications()
        self._spawn(self._poll_position())

    async def _notifications(self) -> None:
        """Registers for play state, song and position changes, one at a time."""
        for watch in (self._watch_status, self._watch_track, self._watch_position):
            ready = asyncio.Event()
            self._spawn(watch(ready))
            try:
                await asyncio.wait_for(ready.wait(), 5)
                self.notified.add(watch.__name__)
            except asyncio.TimeoutError:
                log.info("%s: no notifications from this player", watch.__name__)

    def _on_avrcp_stop(self) -> None:
        self.avrcp_started = False
        self.state["control"] = False
        self.changed()

    async def _refresh(self) -> None:
        """Reads the track's details and the play status."""
        try:
            attrs = await self._ask(lambda: self.avrcp.get_element_attributes(0, ATTRS))
            values = {a.attribute_id: a.attribute_value for a in attrs}
            self.state["title"] = values.get(avrcp.MediaAttributeId.TITLE, "")
            self.state["artist"] = values.get(avrcp.MediaAttributeId.ARTIST_NAME, "")
            self.state["album"] = values.get(avrcp.MediaAttributeId.ALBUM_NAME, "")
            try:
                self.state["duration_ms"] = int(values.get(avrcp.MediaAttributeId.PLAYING_TIME, "0") or 0)
            except ValueError:
                self.state["duration_ms"] = 0
        except Exception as e:  # noqa: BLE001
            log.info("track info: %s", e)
        await self._read_play_status()
        self.changed()

    async def _read_play_status(self) -> None:
        asked = self.news
        try:
            st = await self._ask(self.avrcp.get_play_status)
            if self.news != asked:
                # a play/pause came in while we waited (slow answerers like
                # Windows): this answer is older than that, don't let it undo it
                log.info("play status answer older than the last change: ignored")
                return
            status = PLAY_STATUS.get(st.play_status, "unknown")
            if st.song_length not in (0, 0xFFFFFFFF):
                self.state["duration_ms"] = st.song_length
            if st.song_position != 0xFFFFFFFF:
                status = self._on_position(status, st.song_position)
            self.state["status"] = status
        except Exception as e:  # noqa: BLE001
            log.info("play status: %s", e)

    def _here(self) -> int:
        """Where the song is now, by our clock."""
        s = self.state
        pos = s["position_ms"]
        if s["status"] == "playing" and s["position_at"]:
            pos += int((time.time() - s["position_at"]) * 1000)
        return min(pos, s["duration_ms"] or 10**12)

    def _set_position(self, ms: int) -> None:
        self.state["position_ms"], self.state["position_at"] = ms, time.time()

    def _on_position(self, status: str, raw: int) -> str:
        """Works out playing/paused and the position from what the phone
        reports, returns the status to show.

        Headphones mode, or a phone that says "playing": believe it.
        Otherwise (Android to a plain remote always says "paused", and sends
        the player's last *saved* position):
          * the saved position moving at the pace of time, twice in a row,
            marks a player that saves as it plays: playing while it moves,
            paused once it stops for 2.5 of its usual gaps (3 s at least);
          * with a player that saves only on events, standing still means
            nothing; a jump that matches the time played means it was paused
            on the phone, any other jump is a seek or a new song.
        Our clock runs on between saves, so the position doesn't snap back to
        the stale value at every reading."""
        now = time.time()
        s = self.state
        changed = raw != self.raw
        prev, gap = self.raw, now - self.raw_at
        if changed:
            # (the jumps, not a player saving its place as it plays)
            if prev is None or abs(raw - prev - gap * 1000) > 1500:
                log.info("position %s -> %s ms after %.1f s (said %s)", prev, raw, gap if prev is not None else 0, status)
            self.raw, self.raw_at = raw, now
        if status == "playing" and not (self.audio or self.honest):
            log.info("it says when it's playing: notifications, fewer polls")
            self.honest = True
            self._spawn(self._notifications())
        if self.audio or self.honest:
            if changed or status != "playing":
                self._set_position(raw)
            return status
        shown = s["status"] if s["status"] in ("playing", "paused") else status
        held = now < self.hold_until
        if changed:
            if prev is None:  # first reading
                self._set_position(raw)
                return shown
            moved = raw - prev
            if gap < 0.5:  # two readings close together: nothing to learn
                self._set_position(raw)
                return shown
            in_pace = 0.4 * gap * 1000 <= moved <= gap * 1000 + 2500
            self.in_a_row = self.in_a_row + 1 if in_pace and gap < 6 else 0
            if self.in_a_row >= 2:
                self.ticks = (self.ticks + [gap])[-6:]
            if held:
                return shown
            if self.ticks and self.in_a_row:
                self._set_position(raw)
                return "playing"
            if in_pace and shown == "playing":
                self._set_position(raw)  # it saved its place: paused on the phone
                return "paused"
            # a seek or a new song: keep the state, take the new place
            self._set_position(raw)
            return shown
        if held or not self.ticks or shown != "playing":
            return shown
        usual = sorted(self.ticks)[len(self.ticks) // 2]
        if gap > max(3.0, 2.5 * usual):
            self._set_position(raw + int(min(gap, usual) * 1000))
            return "paused"
        return shown

    async def _watch_status(self, ready: asyncio.Event) -> None:
        try:
            async for status in self.avrcp.monitor_playback_status():
                ready.set()
                new = PLAY_STATUS.get(status, "unknown")
                if new != self.state["status"] and (self.audio or self.honest):
                    self._set_position(self._here())  # the clock stops or starts here
                    self.state["status"] = new
                    self.news += 1
                    self.changed()
                # (and where it is) without waiting: the loop has to subscribe
                # again at once, or the next change would go unheard
                self._spawn(self._read_and_show())
        except Exception as e:  # noqa: BLE001
            log.info("status notifications ended: %s", e)

    async def _watch_track(self, ready: asyncio.Event) -> None:
        first = True
        try:
            async for _uid in self.avrcp.monitor_track_changed():
                ready.set()
                if first:  # the first answer is the current track, already read
                    first = False
                    continue
                self._spawn(self._refresh())  # (not waiting: see _watch_status)
        except Exception as e:  # noqa: BLE001
            log.info("track notifications ended: %s", e)

    async def _read_and_show(self) -> None:
        await self._read_play_status()
        self.changed()

    async def _watch_position(self, ready: asyncio.Event) -> None:
        try:
            async for ms in self.avrcp.monitor_playback_position(1):
                ready.set()
                if ms != 0xFFFFFFFF:
                    self.state["status"] = self._on_position(self.state["status"], ms)
                    self.changed()
        except Exception as e:  # noqa: BLE001
            log.info("position notifications ended: %s", e)

    def _poll_every(self) -> float:
        if self.audio:
            return 5
        if not self.honest:
            return 1  # Android to a plain remote: only the position tells
        # notifications for the state and the position: a slow re-sync will do
        # (and spares slow answerers like Windows); without them, check often
        pushed = {"_watch_status", "_watch_position"} <= self.notified
        return 10 if pushed else 2

    async def _poll_position(self) -> None:
        """Some players never send position updates: ask now and then."""
        n = 0
        while self.avrcp_started:
            # (as a plain remote the position is how we know it's playing)
            # (a device that reports its state also sends notifications: a
            # slow re-sync is enough, and spares slow ones like Windows)
            await asyncio.sleep(self._poll_every())
            n += 1
            if self.state["status"] == "playing" or not self.audio:
                before = (self.state["duration_ms"], self.state["position_ms"])
                await self._read_play_status()
                length, pos = self.state["duration_ms"], self.state["position_ms"]
                # a new song without a notification: another length, or back to the start
                if n % (2 if self.honest else 10) == 0 or length != before[0] or pos < before[1] - 3000:
                    await self._refresh()
                self.changed()

    async def press(self, key) -> None:
        await self._ask(lambda: self.avrcp.send_key_event(key, True))
        await self._ask(lambda: self.avrcp.send_key_event(key, False))

    async def _ask(self, request, timeout: float = 3.0):
        """One AVRCP request at a time, never waiting forever: Bumble has no
        timeout, and a lost answer would otherwise block every request after."""
        async with self.io:
            try:
                return await asyncio.wait_for(request(), timeout)
            except asyncio.TimeoutError:
                log.info("AVRCP request got no answer: freeing its slot")
                self._free_lost_requests()
                raise

    def _free_lost_requests(self) -> None:
        for pending in list(getattr(self.avrcp, "pending_commands", {}).values()):
            if pending.response.done():  # cancelled by the timeout
                try:
                    self.avrcp.recycle_pending_command(pending)
                except Exception:  # noqa: BLE001
                    pass

    async def command(self, name: str) -> str:
        """play_pause | play | pause | next | previous | volume_up | volume_down"""
        if self.keys and not self.keys.ready and self.connection and time.time() > self.keys_retry_at:
            self.keys_retry_at = time.time() + 30
            try:  # the phone may have closed them
                await asyncio.wait_for(self.keys.open(self.connection), 4)
            except asyncio.TimeoutError:
                pass
        if self.keys and self.keys.ready:
            return await self._hid_command(name)
        if not self.avrcp_started:
            return "Not connected to a player."
        if name == "play_pause":
            name = "pause" if self.state["status"] == "playing" else "play"
        keys = {"play": KEY.PLAY, "pause": KEY.PAUSE, "next": KEY.FORWARD, "previous": KEY.BACKWARD}
        if name in keys:
            await self.press(keys[name])
            if name in ("play", "pause"):  # show it straight away; notifications confirm
                self.state["status"] = "playing" if name == "play" else "paused"
                self.changed()
            return ""
        if name in ("volume_up", "volume_down"):
            step = VOLUME_STEP if name == "volume_up" else -VOLUME_STEP
            if avrcp.EventId.VOLUME_CHANGED in self.avrcp.notification_listeners:
                # absolute volume: tell the phone our new level, it follows
                volume = max(0, min(127, self.delegate.volume + step))
                self.delegate.volume = volume
                self.state["volume"] = volume
                self.avrcp.notify_volume_changed(volume)
                self.changed()
            else:
                await self.press(KEY.VOLUME_UP if step > 0 else KEY.VOLUME_DOWN)
            return ""
        return "Unknown command: " + name

    async def _hid_command(self, name: str) -> str:
        want = None
        if name in ("play_pause", "play", "pause"):
            want = name if name != "play_pause" else (
                "pause" if self.state["status"] == "playing" else "play")
        if want and self.is_phone():
            # phones obey Play and Pause on their own: right even when the
            # state shown was wrong
            key = want
        elif want:
            if (want == "play") == (self.state["status"] == "playing") and name != "play_pause":
                return ""  # already so (a toggle would undo it)
            key = "play_pause"
        else:
            key = name
        if not await self.keys.press(key):
            return "Unknown command: " + name
        if want:
            here = self._here()
            self.state["status"] = "playing" if want == "play" else "paused"
            self.news += 1
            self._set_position(here)  # the clock stops or starts from here
            self.hold_until = time.time() + 3
            self.changed()
        elif key in ("next", "previous"):
            self._spawn(self._after_key(1.0, track=True))
        return ""

    async def _after_key(self, delay: float, track: bool = False) -> None:
        await asyncio.sleep(delay)
        if not self.avrcp_started:
            return
        if track:
            await self._refresh()

    # -- tasks ------------------------------------------------------------------

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self.tasks.append(task)
        task.add_done_callback(lambda t: self.tasks.remove(t) if t in self.tasks else None)

    def _cancel_tasks(self) -> None:
        for t in list(self.tasks):
            t.cancel()
        self.tasks.clear()
