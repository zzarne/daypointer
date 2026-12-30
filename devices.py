# SPDX-FileCopyrightText: 2026 Arne Zellentin
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bluetooth worker and a narrow virtual input adapter."""
import asyncio
import os
import pwd
import re
import shutil
import subprocess
import sys
import time
from engine import POSE, BATTERY, KEYS, MOUSE, decode

NAME = "Daydream controller"  # Advertised name; stable across RPA rotation.
MAC = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")


def _ctl(*args):
    """bluetoothctl stdout; empty when unavailable or failing."""
    try:
        return subprocess.run(["bluetoothctl", *args], capture_output=True,
                              text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def diagnose(inspect, address):
    """Print actionable first-run hints on stderr. Silent when all is well."""
    def hint(msg):
        print(f"daypointer: {msg}", file=sys.stderr)

    if not inspect:
        if not os.path.isdir("/sys/module/uinput"):
            hint("uinput module not loaded - sudo modprobe uinput")
        elif not os.access("/dev/uinput", os.W_OK):
            hint('no write access - sudo setfacl -m "u:$(id -un):rw" /dev/uinput')
    try:
        out = subprocess.run(["getfacl", "-b", "/dev/uinput"], capture_output=True,
                             text=True, timeout=3).stdout
        user = pwd.getpwuid(os.getuid()).pw_name
        if re.search(rf"^user:{re.escape(user)}:", out, re.M):
            hint('revoke after quit - sudo setfacl -x "u:$(id -un)" /dev/uinput')
    except (OSError, subprocess.SubprocessError, KeyError):
        pass
    if not shutil.which("bluetoothctl"):
        return
    if "Powered: no" in _ctl("show"):
        hint("bluetooth off - sudo systemctl enable --now bluetooth")
        return
    if address and MAC.fullmatch(address.upper()):
        info = _ctl("info", address.upper())
        if "Connected: yes" in info:
            hint(f"{address} held by the OS - bluetoothctl disconnect {address}")
        elif "Paired: yes" not in info:
            hint(f"pair first - bluetoothctl pair {address} && bluetoothctl trust {address}")
        elif "Trusted: no" in info:
            hint(f"trust for notifications - bluetoothctl trust {address}")


async def _held(address):
    """True when bluetoothctl reports the controller connected by the OS."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "bluetoothctl", "info", address,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 5)
    except OSError:
        return False
    return b"Connected: yes" in out


class Output:
    def __init__(self, debug=False):
        from evdev import UInput, ecodes as e
        self.debug = debug
        self.e = e
        self.mouse = {k: getattr(e, "BTN_" + v) for k, v in MOUSE.items()}
        self.keys = {k: getattr(e, "KEY_" + v) for k, v in KEYS.items()}
        self.pointer = self.keyboard = None
        try:
            self.pointer = UInput({e.EV_KEY: list(self.mouse.values()),
                                   e.EV_REL: [e.REL_X, e.REL_Y]}, name="DayPointer mouse")
            self.keyboard = UInput({e.EV_KEY: list(self.keys.values())},
                                    name="DayPointer remote")
        except Exception as exc:
            if self.pointer is not None:
                self.pointer.close()
            if isinstance(exc, OSError):
                state = "loaded" if os.path.isdir("/sys/module/uinput") else "missing"
                raise OSError(f"{exc} (uinput module {state})") from exc
            raise

    def send(self, action, value):
        e = self.e
        if self.debug:
            detail = str(value) if action == "move" else \
                f"{action} {'down' if value else 'up'}"
            print("uevent: " + detail, file=sys.stderr)
        if action == "move":
            for code, n in zip((e.REL_X, e.REL_Y), value):
                if n:
                    self.pointer.write(e.EV_REL, code, n)
            self.pointer.syn()
        else:
            mouse = action in self.mouse
            device = self.pointer if mouse else self.keyboard
            code = (self.mouse if mouse else self.keys)[action]
            device.write(e.EV_KEY, code, int(value))
            device.syn()

    def close(self):
        try:
            self.pointer.close()
        finally:
            self.keyboard.close()


async def discover(address, timeout):
    """Find the controller by address, then by advertised name.

    The controller rotates its private advertising address, so a saved
    address goes stale; the name is the durable identity.
    """
    from bleak import BleakError, BleakScanner
    for finder, key in ((BleakScanner.find_device_by_address, address),
                        (BleakScanner.find_device_by_name, NAME)):
        try:
            device = await finder(key, timeout=timeout)
        except BleakError:
            device = None
        if device is not None:
            return device
    held = " • OS holds the connection" if await _held(address) else ""
    raise BleakError(f"Device with address {address} was not found{held}")


async def battery_report(client, events):
    """Read, then subscribe to, the standard Battery Level characteristic."""
    def report(_, data):
        try:
            events.put(("battery", int(data[0])))
        except (ValueError, IndexError):
            pass

    try:
        events.put(("battery", int((await client.read_gatt_char(BATTERY))[0])))
    except Exception:
        pass
    try:
        await client.start_notify(BATTERY, report)
    except Exception:
        pass


async def receive(address, events):
    from bleak import BleakClient

    def notify(_, data):
        try:
            events.put(("sample", time.monotonic(), decode(data)))
        except ValueError as exc:
            events.put(("error", str(exc)))

    while True:
        try:
            if await _held(address):
                events.put(("status", "held",
                            "OS holds the controller • disconnect in Bluetooth settings"))
                await asyncio.sleep(3)
                continue
            events.put(("status", "searching", "Searching • press Home to wake"))
            device = await discover(address, 12)
            async with BleakClient(device, timeout=12) as client:
                await client.start_notify(POSE, notify)
                events.put(("status", "connected", "Connected • waiting for data"))
                await battery_report(client, events)
                while client.is_connected:
                    await asyncio.sleep(.2)
        except Exception as exc:
            events.put(("status", "searching", f"Retrying • {exc}"))
        else:
            events.put(("status", "searching", "Disconnected"))
        await asyncio.sleep(3)


def worker(address, events, stop):
    async def run():
        task = asyncio.create_task(receive(address, events))
        while not stop.is_set() and not task.done():
            await asyncio.sleep(.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    try:
        asyncio.run(run())
    except Exception as exc:
        events.put(("error", str(exc)))
