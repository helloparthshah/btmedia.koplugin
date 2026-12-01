"""
Borrowing the Bluetooth chip from the Kindle (MediaTek models: Paperwhite 5/6,
Scribe, Basic 2022/2024) and giving it back.

The chip is reached through /dev/stpbt, which Amazon's Bluetooth services
(acsbtfd, btmanagerd) keep open. While we run they are stopped through upstart
(never killed: upstart would respawn them), and afterwards started again, so
the Kindle's own Bluetooth (audiobooks, VoiceView) comes back.

Steps follow what kindle-hid-passthrough documents for MediaTek Kindles
(load wmt_cdev_bt.ko if needed, `wmt_cli bluetooth on`, stop the two jobs),
written independently here.
"""

from __future__ import annotations

import glob
import logging
import os
import subprocess
import time

log = logging.getLogger("btmedia.kindle")

DEVICE = "/dev/stpbt"
STOCK_JOBS = ("btmanagerd", "acsbtfd")
# Wi-Fi shares the combo chip: never touch these
CRITICAL = ("wmt_service", "mtk_wmtd", "wifid", "wifim", "stp_main", "mtk_stp_psm", "connfem")
WMT_CLI = "/usr/bin/wmt_cli"
INITCTL = "/sbin/initctl"


def run(cmd: list[str], timeout: float = 10) -> tuple[int, str]:
    """Runs a Kindle command with a clean environment (our bundled libraries
    must not leak into the system's programs)."""
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return p.returncode, (p.stdout + p.stderr).strip()
    except FileNotFoundError:
        return 127, "not found: " + cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "timed out: " + " ".join(cmd)


def holders(path: str = DEVICE) -> dict[int, str]:
    """Processes that have `path` open: {pid: command name}."""
    found = {}
    for fd in glob.glob("/proc/[0-9]*/fd/*"):
        try:
            if os.readlink(fd) == path:
                pid = int(fd.split("/")[2])
                with open(f"/proc/{pid}/comm") as f:
                    found[pid] = f.read().strip()
        except OSError:
            continue
    return found


def job_running(job: str) -> bool:
    code, out = run([INITCTL, "status", job])
    return code == 0 and "start/running" in out


class Chip:
    """Use as: chip.take() before opening the transport, chip.give_back() after."""

    def __init__(self) -> None:
        self.stopped: list[str] = []

    def available(self) -> str | None:
        """None if this looks like a supported Kindle, else why not."""
        if not os.path.exists(DEVICE):
            return f"{DEVICE} not found: this Kindle's Bluetooth isn't supported yet (MediaTek models only)."
        return None

    def take(self) -> None:
        problem = self.available()
        if problem:
            raise RuntimeError(problem)
        # driver for /dev/stpbt, if the kernel hasn't loaded it
        uname = os.uname().release
        module = f"/lib/modules/{uname}/extra/wmt_cdev_bt.ko"
        if os.path.exists(module):
            with open("/proc/modules") as f:
                if "wmt_cdev_bt" not in f.read():
                    log.info("loading %s", module)
                    run(["insmod", module])
                    time.sleep(0.5)
        # power the Bluetooth side of the combo chip on
        code, out = run([WMT_CLI, "bluetooth", "on"], timeout=10)
        if code == 124:
            raise RuntimeError("The Kindle's chip service didn't bring Bluetooth up. Try again in a moment.")
        if code != 0:
            log.warning("wmt_cli: %s", out)
        # stop Amazon's Bluetooth services if they hold the chip
        held = holders()
        if any(name in CRITICAL for name in held.values()):
            raise RuntimeError("A system service is using the Bluetooth chip; not taking it.")
        for job in STOCK_JOBS:
            if job_running(job):
                log.info("stopping %s", job)
                code, out = run([INITCTL, "stop", job])
                if code == 0:
                    self.stopped.append(job)
                else:
                    log.warning("stop %s: %s", job, out)
        for _ in range(20):
            if not holders():
                return
            time.sleep(0.25)
        left = holders()
        if left:
            raise RuntimeError("Bluetooth chip still in use by: " + ", ".join(sorted(set(left.values()))))

    def give_back(self) -> None:
        """Starts Amazon's Bluetooth services again (only those we stopped)."""
        # in the original order: btmanagerd first
        for job in [j for j in STOCK_JOBS if j in self.stopped]:
            if job_running(job):  # btmanagerd starts acsbtfd itself
                continue
            log.info("starting %s", job)
            code, out = run([INITCTL, "start", job])
            if code != 0:
                log.warning("start %s: %s", job, out)
        self.stopped = []
