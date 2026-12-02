"""
Media keys over Bluetooth HID: the Kindle also shows up as a tiny keyboard
with only play/pause, next, previous and volume keys (like a Bluetooth media
remote).

Why: Android only obeys AVRCP keys from the device it plays audio through
(PLAY excepted, which instead moves the audio there). Keyboard media keys go
to whatever is playing, wherever the sound goes, and Windows, macOS and Linux
handle them the same way.
"""

from __future__ import annotations

import asyncio
import logging

from bumble import core, hid, l2cap, sdp
from bumble.device import Connection, Device

log = logging.getLogger("btmedia.hid")

HID_HANDLE = 0x00010004

# One input report (id 1, two bytes): one bit per Consumer Control key
# (play and pause on their own: a phone obeys them whatever it's doing, so a tap
# on ⏸ always pauses, even if the screen had the state wrong)
KEYS = ["play_pause", "next", "previous", "volume_up", "volume_down", "mute", "stop", "play", "pause"]
USAGES = [0xCD, 0xB5, 0xB6, 0xE9, 0xEA, 0xE2, 0xB7, 0xB0, 0xB1]
REPORT_BYTES = 2
REPORT_ID = 1
REPORT_DESCRIPTOR = bytes([
    0x05, 0x0C,        # Usage Page (Consumer)
    0x09, 0x01,        # Usage (Consumer Control)
    0xA1, 0x01,        # Collection (Application)
    0x85, REPORT_ID,   #   Report ID
    0x15, 0x00,        #   Logical Minimum (0)
    0x25, 0x01,        #   Logical Maximum (1)
    0x75, 0x01,        #   Report Size (1)
    0x95, len(USAGES), #   Report Count
    *[b for u in USAGES for b in (0x09, u)],  # Usage (each key)
    0x81, 0x02,        #   Input (Data, Variable, Absolute)
    0x75, 0x01,        #   Report Size (1)
    0x95, 8 * REPORT_BYTES - len(USAGES),  # padding to whole bytes
    0x81, 0x03,        #   Input (Constant)
    0xC0,              # End Collection
])


def sdp_record(handle: int = HID_HANDLE) -> list[sdp.ServiceAttribute]:
    """The HID service record a host reads to know this is a keyboard-ish
    remote and how to connect to it."""
    E, A = sdp.DataElement, sdp.ServiceAttribute
    return [
        A(sdp.SDP_SERVICE_RECORD_HANDLE_ATTRIBUTE_ID, E.unsigned_integer_32(handle)),
        A(sdp.SDP_SERVICE_CLASS_ID_LIST_ATTRIBUTE_ID,
          E.sequence([E.uuid(core.BT_HUMAN_INTERFACE_DEVICE_SERVICE)])),
        A(sdp.SDP_PROTOCOL_DESCRIPTOR_LIST_ATTRIBUTE_ID, E.sequence([
            E.sequence([E.uuid(core.BT_L2CAP_PROTOCOL_ID), E.unsigned_integer_16(hid.HID_CONTROL_PSM)]),
            E.sequence([E.uuid(core.BT_HIDP_PROTOCOL_ID)]),
        ])),
        A(sdp.SDP_BROWSE_GROUP_LIST_ATTRIBUTE_ID,
          E.sequence([E.uuid(sdp.SDP_PUBLIC_BROWSE_ROOT)])),
        A(sdp.SDP_LANGUAGE_BASE_ATTRIBUTE_ID_LIST_ATTRIBUTE_ID, E.sequence([
            E.unsigned_integer_16(0x656E), E.unsigned_integer_16(0x006A), E.unsigned_integer_16(0x0100),
        ])),
        A(sdp.SDP_BLUETOOTH_PROFILE_DESCRIPTOR_LIST_ATTRIBUTE_ID, E.sequence([
            E.sequence([E.uuid(core.BT_HUMAN_INTERFACE_DEVICE_SERVICE), E.unsigned_integer_16(0x0101)]),
        ])),
        A(sdp.SDP_ADDITIONAL_PROTOCOL_DESCRIPTOR_LIST_ATTRIBUTE_ID, E.sequence([E.sequence([
            E.sequence([E.uuid(core.BT_L2CAP_PROTOCOL_ID), E.unsigned_integer_16(hid.HID_INTERRUPT_PSM)]),
            E.sequence([E.uuid(core.BT_HIDP_PROTOCOL_ID)]),
        ])])),
        A(0x0100, E.text_string(b"Kindle Remote")),        # service name
        A(0x0201, E.unsigned_integer_16(0x0111)),         # HID parser version
        A(0x0202, E.unsigned_integer_8(0x0C)),            # subclass: remote control
        A(0x0203, E.unsigned_integer_8(0x00)),            # country code
        A(0x0204, E.boolean(True)),                       # virtual cable
        A(0x0205, E.boolean(True)),                       # we may reconnect
        A(0x0206, E.sequence([E.sequence([
            E.unsigned_integer_8(0x22), E.text_string(REPORT_DESCRIPTOR)]),
        ])),
        A(0x0207, E.sequence([E.sequence([
            E.unsigned_integer_16(0x0409), E.unsigned_integer_16(0x0100)]),
        ])),
        A(0x020B, E.unsigned_integer_16(0x0100)),         # HID profile version
        A(0x020C, E.unsigned_integer_16(0x0C80)),         # supervision timeout
        A(0x020D, E.boolean(True)),                       # normally connectable
        A(0x020E, E.boolean(False)),                      # not a boot keyboard
    ]


class MediaKeys:
    """The HID device side. The host (phone/PC) opens the two HID channels
    after pairing; on a reconnect we open them ourselves."""

    def __init__(self, device: Device) -> None:
        self.hid = hid.Device(device)
        # answer the host's control requests (we have one input report)
        self.hid.register_get_report_cb(self._get_report)
        self.hid.register_set_report_cb(lambda *_: hid.Device.GetSetStatus(status=hid.Device.GetSetReturn.SUCCESS))
        self.hid.register_get_protocol_cb(lambda: hid.Device.GetSetStatus(data=bytes([1]), status=hid.Device.GetSetReturn.SUCCESS))
        self.hid.register_set_protocol_cb(lambda _m: hid.Device.GetSetStatus(status=hid.Device.GetSetReturn.SUCCESS))
        self.lock = asyncio.Lock()
        # only the device in use may open the channels (Bumble would adopt
        # those of any device that connects)
        self.current = None
        adopt = self.hid.on_l2cap_channel_open

        def on_open(channel):
            if self.current is not None and channel.connection is not self.current:
                log.info("media keys: a channel from another device, closed")
                asyncio.ensure_future(channel.disconnect())
                return
            adopt(channel)

        self.hid.on_l2cap_channel_open = on_open

    def _get_report(self, report_id, report_type, buffer_size):
        if report_type == hid.Message.ReportType.INPUT_REPORT:
            return hid.Device.GetSetStatus(data=bytes(REPORT_BYTES), status=hid.Device.GetSetReturn.SUCCESS)
        return hid.Device.GetSetStatus(status=hid.Device.GetSetReturn.REPORT_ID_NOT_FOUND)

    @staticmethod
    def _open(channel) -> bool:
        return channel is not None and channel.state == l2cap.ClassicChannel.State.OPEN

    @property
    def ready(self) -> bool:
        return self._open(self.hid.l2cap_intr_channel)

    async def open(self, connection: Connection) -> bool:
        """Opens the HID channels if the host hasn't (only works with a host
        that paired with us as a keyboard)."""
        if self.ready:
            return True
        self.hid.connection = connection
        try:
            # (channels we opened aren't cleared by Bumble when they close)
            if not self._open(self.hid.l2cap_ctrl_channel):
                await self.hid.connect_control_channel()
            if not self._open(self.hid.l2cap_intr_channel):
                await self.hid.connect_interrupt_channel()
            log.info("media keys connected")
            return True
        except Exception as e:  # noqa: BLE001
            log.info("media keys: %s", e)
            return False

    async def press(self, key: str) -> bool:
        if not self.ready or key not in KEYS:
            return False
        bit = 1 << KEYS.index(key)
        async with self.lock:
            self.hid.send_data(bytes([REPORT_ID]) + bit.to_bytes(REPORT_BYTES, "little"))
            await asyncio.sleep(0.05)
            self.hid.send_data(bytes([REPORT_ID]) + bytes(REPORT_BYTES))
        return True
