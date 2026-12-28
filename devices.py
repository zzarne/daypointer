"""Bluetooth worker and a narrow virtual input adapter."""
import asyncio
import os
import time
from engine import POSE, KEYS, MOUSE, decode

NAME = "Daydream controller"  # Advertised name; stable across RPA rotation.


class Output:
    def __init__(self):
        from evdev import UInput, ecodes as e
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
    raise BleakError(f"Device with address {address} was not found.")


async def receive(address, events):
    from bleak import BleakClient

    def notify(_, data):
        try:
            events.put(("sample", time.monotonic(), decode(data)))
        except ValueError as exc:
            events.put(("error", str(exc)))

    while True:
        try:
            events.put(("status", "Searching • press Home to wake"))
            device = await discover(address, 12)
            async with BleakClient(device, timeout=12) as client:
                await client.start_notify(POSE, notify)
                events.put(("status", "Connected • waiting for data"))
                while client.is_connected:
                    await asyncio.sleep(.2)
        except Exception as exc:
            events.put(("status", f"Retrying • {exc}"))
        else:
            events.put(("status", "Disconnected"))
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
