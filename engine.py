# SPDX-FileCopyrightText: 2026 Arne Zellentin
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure packet decoder and state machine. No desktop or Bluetooth imports."""
from collections import Counter
from dataclasses import dataclass
from math import trunc

POSE = "00000001-1000-1000-8000-00805f9b34fb"
BATTERY = "00002a19-0000-1000-8000-00805f9b34fb"  # standard Battery Level, %
# Wire bit order from least significant bit. Keep independent of UI order.
BUTTONS = ("Pad", "Home", "App", "Volume -", "Volume +", "Upside")
CYCLE = "Cycle profiles / reset"
TOGGLE = "Toggle config"
DEFAULT = {"Pad": "Left click", "App": "Clutch", "Home": CYCLE,
           "Volume +": "KEY_PAGEUP (previous slide)",
           "Volume -": "KEY_PAGEDOWN (next slide)"}
FLIP_G = -.5  # virtual Upside button: accel Y below -0.5 g = clearly upside down
KEYS = {"KEY_PAGEDOWN (next slide)": "PAGEDOWN",
        "KEY_PAGEUP (previous slide)": "PAGEUP",
        "KEY_F5 (start slide show)": "F5",
        "KEY_ESC (end slide show)": "ESC",
        "KEY_B (blank screen)": "B",
        "KEY_SPACE": "SPACE",
        "KEY_LEFT": "LEFT",
        "KEY_RIGHT": "RIGHT",
        "KEY_UP": "UP",
        "KEY_DOWN": "DOWN",
        "KEY_VOLUMEUP (volume +)": "VOLUMEUP",
        "KEY_VOLUMEDOWN (volume -)": "VOLUMEDOWN"}
MOUSE = {"Left click": "LEFT", "Right click": "RIGHT", "Middle click": "MIDDLE"}
ACTIONS = ["Off", "Clutch", CYCLE, "Reset", TOGGLE, *MOUSE, *KEYS]


@dataclass(frozen=True)
class Sample:
    tick: int
    gyro: tuple
    touch: tuple
    buttons: int
    accel: tuple = (0., 0., 0.)  # g; accel Y < FLIP_G raises the virtual button


def decode(data):
    if len(data) != 20:
        raise ValueError(f"Expected 20 bytes, received {len(data)}")
    word = int.from_bytes(data, "big")

    def field(offset, width):
        return (word >> (160 - offset - width)) & ((1 << width) - 1)

    def rate(offset, scale):
        raw = field(offset, 13)
        return (raw - 8192 if raw >= 4096 else raw) * scale / 4095

    return Sample(field(0, 9), tuple(rate(i, 2048) for i in (92, 105, 118)),
                  (field(131, 8), field(139, 8)), field(147, 5),
                  tuple(rate(i, 8) for i in (53, 66, 79)))


def combined(s):
    """Physical button bits plus the virtual Upside bit (same bit order)."""
    return s.buttons | (1 << (len(BUTTONS) - 1) if s.accel[1] < FLIP_G else 0)


class Engine:
    """Emit (action, pressed), ('move', (dx, dy)) or ('cycle', True). Seconds.

    combos: {mask int -> action}. A combo is active while every bit of its
    mask is in the pressed set; among matching combos only the most specific
    (largest popcount, ties in config order) emits, and it suppresses the
    individual bindings of the buttons its mask covers.
    """
    def __init__(self, emit, bindings=None, clutch_gyro=False, speed=24,
                 dead=1.5, yaw=1, invert_x=False, invert_y=False, tol=4, bias=None,
                 pad_clutch=False, combos=None, clutch_upright=False):
        self.emit = emit
        self.bindings = bindings or DEFAULT
        self.combos = combos or {}
        self.clutch_gyro = clutch_gyro
        self.clutch_upright = clutch_upright
        self.speed, self.dead, self.yaw = speed, dead, yaw
        self.tol = tol
        self.pad_clutch = pad_clutch
        self.sign = (1 if invert_x else -1, 1 if invert_y else -1)
        self.down = Counter()
        self.tick = self.last = self.hold = None
        self.armed = False
        self.buttons = None
        self.calibrate()
        if bias and len(bias) == 3:
            self.bias = [float(b) for b in bias]
            self.ready = True

    def clear_motion(self):
        self.frac = [0., 0.]
        self.touch = (0, 0)
        self.active = False

    def calibrate(self):
        self.bias = [0.] * 3
        self.still = []
        self.ready = False
        self.clear_motion()

    def release(self):
        for action in list(self.down):
            if action in MOUSE:
                self.emit(action, False)
        self.down.clear()
        self.hold = self.last = self.tick = None
        self.armed = False
        self.still.clear()
        self.clear_motion()

    def button(self, action, pressed, now):
        if action in MOUSE:
            self.emit(action, pressed)
        elif action in KEYS and pressed:
            self.emit(action, True)
            self.emit(action, False)
        elif action == CYCLE:
            if pressed:
                self.hold = now
            elif self.hold is not None:
                self.hold = None
                self.emit("cycle", True)
                self.clear_motion()
        elif action == "Reset" and pressed:
            self.calibrate()
        elif action == TOGGLE and pressed:
            self.emit("toggle", True)

    def learn(self, gyro):
        # Only accept a sustained, near-stationary window. Track slow bias changes.
        if max(map(abs, gyro)) > (self.tol / 2 if self.ready else self.tol):
            self.still.clear()
            return
        self.still.append(gyro)
        if len(self.still) >= 40:
            axes = list(zip(*self.still))
            if all(max(a) - min(a) <= self.tol / 2 for a in axes):
                weight = .06 if self.ready else 1
                for i, a in enumerate(axes):
                    self.bias[i] += weight * (sum(a) / len(a) - self.bias[i])
                self.ready = True
            self.still.clear()

    def feed(self, s, now):
        if self.last is not None and now - self.last > .35:
            self.release()
        dt = 0 if self.tick is None else (s.tick - self.tick) % 512
        self.tick, self.last = s.tick, now
        self.learn(s.gyro)
        buttons = combined(s)
        # Ignore wake-up presses and buttons held across a reconnect.
        if not self.armed:
            self.armed = not buttons
            return
        # The virtual Upside button joins the physical bits, so combos can use it.
        # Most specific combo wins; it suppresses the covered buttons'
        # individual bindings (ties among combos: config order).
        best = max((m for m in self.combos if m & ~buttons == 0),
                   key=lambda m: bin(m).count("1"), default=None)
        self.buttons = buttons
        upside = buttons & (1 << (len(BUTTONS) - 1))
        current = Counter(self.bindings.get(name, "Off")
                          for i, name in enumerate(BUTTONS)
                          if buttons & (1 << i) and not (best or 0) & (1 << i)
                          and self.bindings.get(name, "Off") != "Off")
        if best is not None:
            current[self.combos[best]] += 1
        # Clutch upright: upside-down counts as a held clutch, a second
        # clutch next to the physical binding (mouse mode freezes, presenter
        # mode moves; combo-set Clutch is unaffected).
        if self.clutch_upright and upside:
            current["Clutch"] += 1
        if self.hold is not None and now - self.hold >= .75:
            self.hold = None
            self.calibrate()
        for action in self.down.keys() - current.keys():
            self.button(action, False, now)
        for action in current.keys() - self.down.keys():
            self.button(action, True, now)
        self.down = current
        # Clutch gyro inverts the gating: App held moves, released freezes
        # (and vice versa). Pad swipe stays live with clutch gyro unless
        # pad_clutch. Freeze while cycling/resetting.
        active = self.clutch_gyro == bool(current["Clutch"])
        live = active or (self.clutch_gyro and not self.pad_clutch)
        if not live or current[CYCLE] or current["Reset"]:
            self.clear_motion()
            return
        delta = [0., 0.]
        if active and self.active and self.ready and 0 < dt <= 50:
            for i, axis in enumerate((self.yaw, 0)):
                v = s.gyro[axis] - self.bias[axis]
                if abs(v) > self.dead:
                    delta[i] = self.sign[i] * v * self.speed * dt / 1000
        if s.touch != (0, 0) and self.touch != (0, 0):
            for i in range(2):
                delta[i] += 3 * (s.touch[i] - self.touch[i])
        self.touch, self.active = s.touch, True
        for i in range(2):
            self.frac[i] += delta[i]
            delta[i] = trunc(self.frac[i])
            self.frac[i] -= delta[i]
        if any(delta):
            self.emit("move", tuple(delta))
