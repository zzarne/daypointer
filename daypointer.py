#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Arne Zellentin
# SPDX-License-Identifier: GPL-3.0-or-later
"""DayPointer desktop controls. Starts automatically when an address is configured."""
import argparse
import math
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

from PyQt6.QtCore import QLockFile, QPointF, QSettings, QTimer, QSize, Qt
from PyQt6.QtGui import QIcon, QPainter, QPen, QPolygonF, QColor, QPixmap
from PyQt6.QtWidgets import (QApplication, QWidget, QLabel, QPushButton, QComboBox,
                             QCheckBox, QFormLayout, QHBoxLayout,
                             QSystemTrayIcon, QMenu, QDoubleSpinBox, QMessageBox)
from devices import Output, worker, diagnose, MAC
from engine import Engine, ACTIONS, DEFAULT

LOW = 20  # battery percent at which the tray icon shows a low badge


def icon(presenting, color, battery=None):
    pic = QPixmap(QSize(64, 64))
    pic.fill(QColor("transparent"))
    p = QPainter(pic)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(color))
    p.drawEllipse(1, 1, 62, 62)
    p.setPen(QColor("white"))
    font = p.font()
    font.setPixelSize(40)
    font.setBold(True)
    p.setFont(font)
    p.drawText(0, 0, 64, 64, 132, "P" if presenting else "M")
    if battery is not None and battery <= LOW:
        p.setBrush(QColor("#c0392b"))
        p.drawRoundedRect(37, 40, 20, 13, 3, 3)
        p.setBrush(QColor("white"))
        p.drawRect(58, 43, 3, 7)
    p.end()
    return QIcon(pic)


def tool_icon(kind):
    """Monochrome glyph for the address-row buttons; palette-aware color."""
    pic = QPixmap(QSize(24, 24))
    pic.fill(QColor("transparent"))
    p = QPainter(pic)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    app = QApplication.instance()
    color = app.palette().buttonText().color() if app else QColor("white")
    pen = QPen(color)
    pen.setWidthF(2.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    c, r = 12.0, 8.0
    if kind == "reload":
        # Qt arcs: point(a) = c + r(cos a, -sin a), positive span CCW on
        # screen. Start 60/span -330 sweeps screen 300->270 (gap 12-1 h);
        # head at screen 270 caps the sweep end, tangent clockwise.
        p.drawArc(4, 4, 16, 16, 60 * 16, -330 * 16)
        a = math.radians(270)
        tip = (c + r * math.cos(a), c + r * math.sin(a))
        tx, ty = -math.sin(a), math.cos(a)
        nx, ny = math.cos(a), math.sin(a)
        p1 = (tip[0] - 6.0 * tx + 2.2 * nx, tip[1] - 6.0 * ty + 2.2 * ny)
        p2 = (tip[0] - 6.0 * tx - 2.2 * nx, tip[1] - 6.0 * ty - 2.2 * ny)
        p.setBrush(color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(QPolygonF([QPointF(*tip), QPointF(*p1), QPointF(*p2)]))
    else:
        pen.setWidthF(2.2)
        p.setPen(pen)
        p.drawEllipse(QPointF(c, c), 6.5, 6.5)
        pen.setWidthF(2.6)
        p.setPen(pen)
        for i in range(8):
            a = math.radians(i * 45)
            p.drawLine(QPointF(c + 6.0 * math.cos(a), c + 6.0 * math.sin(a)),
                       QPointF(c + 10.0 * math.cos(a), c + 10.0 * math.sin(a)))
        pen.setWidthF(1.8)
        p.setPen(pen)
        p.drawEllipse(QPointF(c, c), 2.2, 2.2)
    p.end()
    return QIcon(pic)


class Panel(QWidget):
    def __init__(self, inspect=False, autostart=True):
        super().__init__()
        self.setWindowTitle("DayPointer")
        self.setMinimumWidth(420)
        self.store = QSettings("DayPointer", "DayPointer")
        self.engine = self.output = self.thread = None
        self.pending = False
        self.conn = "idle"
        self.battery = None
        self.last_sample = None
        self.testing = False
        self.mode = self.store.value("presenting", True, type=bool)
        self.saved = self.mode
        self.bias_sig = str(self.store.value("bias", ""))
        if autostart:
            address = self.store.value("address", "").strip().upper()
            if MAC.fullmatch(address):
                self.pending = (address, inspect)
        self.form = QFormLayout(self)
        self.state = QLabel("Pair in Bluetooth settings, then choose a controller.")
        self.state.setWordWrap(True)
        self.state.setTextFormat(Qt.TextFormat.PlainText)
        self.form.addRow(self.state)
        self.address = QComboBox()
        self.address.setEditable(True)
        self.address.setMinimumContentsLength(17)
        self.address.setEditText(self.store.value("address", ""))
        tools = []
        for kind, tip, fn in (("reload", "Paired devices", self.paired),
                              ("gear", "Bluetooth settings", self.bluetooth)):
            button = QPushButton()
            button.setIcon(tool_icon(kind))
            button.setIconSize(QSize(20, 20))
            button.setToolTip(tip)
            button.setFixedSize(QSize(32, 32))
            button.clicked.connect(fn)
            tools.append(button)
        row = QHBoxLayout()
        row.addWidget(self.address)
        for button in tools:
            row.addWidget(button)
        self.form.addRow("Bluetooth address", row)
        self.switch = QPushButton()
        self.switch.clicked.connect(self.toggle)
        self.form.addRow(self.switch)
        self.bind = {}
        for name, default in DEFAULT.items():
            box = QComboBox()
            box.addItems(ACTIONS)
            box.setCurrentText(self.store.value(name, default))
            self.form.addRow(name, box)
            self.bind[name] = box
        self.speed = self.spin("Speed (px/°)", "speed", 24, 1, 100)
        self.dead = self.spin("Dead zone (°/s)", "dead", 1.5, 0, 12)
        self.ctol = self.spin("Calibration tol (°/s)", "ctol", 4, 2, 16)
        self.axis = QComboBox()
        self.axis.addItems(["Y", "Z"])
        self.axis.setCurrentText(self.store.value("axis", "Y"))
        self.form.addRow("Yaw axis", self.axis)
        self.inv = []
        for axis in "XY":
            box = QCheckBox("Reverse gyro " + axis)
            box.setChecked(self.store.value(axis, False, type=bool))
            self.inv.append(box)
        self.form.addRow(*self.inv)
        self.pad_clutch = QCheckBox("Clutch pad swipe")
        self.pad_clutch.setChecked(self.store.value("pad_clutch", False, type=bool))
        self.form.addRow(self.pad_clutch)
        self.row(("Reset bindings", self.defaults), ("Recalibrate", self.reset),
                 ("About", self.about))
        self.raw = QLabel("No readings")
        self.raw.setWordWrap(True)
        self.raw.setTextFormat(Qt.TextFormat.PlainText)
        self.form.addRow(self.raw)
        buttons = [("Inspect", lambda: self.start(True))]
        if not inspect:
            buttons.append(("Apply && start", lambda: self.start(False)))
        self.row(*buttons, ("Stop", self.stop), ("Quit", self.quit))
        self.tray = QSystemTrayIcon(self)
        self.menu = QMenu(self)
        self.menu.addAction("Settings", self.reveal)
        self.change = self.menu.addAction("Switch mode", self.toggle)
        self.menu.addAction("Recalibrate", self.reset)
        self.menu.addAction("Bluetooth settings", self.bluetooth)
        self.menu.addAction("Stop input", self.stop)
        self.menu.addAction("Quit", self.quit)
        self.menu.addAction("About", self.about)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self.activate)
        self.refresh()
        self.tray.show()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(12)

    def spin(self, label, name, default, low, high):
        box = QDoubleSpinBox()
        box.setRange(low, high)
        box.setSingleStep(.5)
        box.setValue(self.store.value(name, default, type=float))
        self.form.addRow(label, box)
        return box

    def row(self, *items):
        layout = QHBoxLayout()
        for title, fn in items:
            button = QPushButton(title)
            button.clicked.connect(fn)
            layout.addWidget(button)
        self.form.addRow(layout)

    def defaults(self):
        for name, box in self.bind.items():
            box.setCurrentText(DEFAULT[name])

    def bluetooth(self):
        options = [["systemsettings", "kcm_bluetooth"], ["gnome-control-center", "bluetooth"]]
        if "GNOME" in os.getenv("XDG_CURRENT_DESKTOP", ""):
            options.reverse()
        for cmd in options + [["blueman-manager"]]:
            if shutil.which(cmd[0]):
                subprocess.Popen(cmd)
                return
        self.state.setText("Open Bluetooth settings manually or use bluetoothctl.")

    def paired(self):
        try:
            result = subprocess.run(["bluetoothctl", "devices", "Paired"],
                                    capture_output=True, text=True, timeout=3, check=True)
            addresses = [line.split()[1] for line in result.stdout.splitlines()
                         if line.startswith("Device ") and "daydream" in line.lower()]
            self.address.clear()
            self.address.addItems(addresses)
            if not addresses:
                self.state.setText("No paired Daydream by name. Paste its address manually.")
                QMessageBox.warning(self, "Paired devices",
                                    "No paired Daydream by name.\nPaste its address manually.")
            elif len(addresses) == 1:
                self.address.setCurrentText(addresses[0])
                self.state.setText("Paired Daydream: " + addresses[0])
                QMessageBox.information(self, "Paired devices",
                                        "Paired Daydream:\n" + addresses[0])
            else:
                self.state.setText("Paired Daydream: " + ", ".join(addresses))
                QMessageBox.information(self, "Paired devices",
                                        "Paired Daydream:\n" + "\n".join(addresses))
        except (OSError, subprocess.SubprocessError) as exc:
            self.state.setText(str(exc))

    def tray_color(self):
        state = self.conn
        if state == "connected" and self.engine is not None and not self.engine.ready:
            state = "calibrating"
        colors = {"idle": "#808080", "searching": "#d0a030", "held": "#c0392b",
                  "calibrating": "#2e86de"}
        return colors.get(state, "#007773" if self.mode else "#5b43bd")

    def refresh(self):
        name = "Presenter" if self.mode else "Mouse"
        target = "Mouse" if self.mode else "Presenter"
        self.switch.setText(name + "   →   Switch to " + target)
        self.change.setText("Switch to " + target)
        mark = icon(self.mode, self.tray_color(), self.battery)
        self.tray.setIcon(mark)
        self.setWindowIcon(mark)
        tip = "DayPointer • " + name + " • " + self.state.text()[:90]
        if self.battery is not None:
            tip += f" • Battery {self.battery}%"
        self.tray.setToolTip(tip)
        if self.saved != self.mode:
            self.saved = self.mode
            self.store.setValue("presenting", self.mode)

    def redraw(self):
        s = self.last_sample
        if s is None:
            self.raw.setText("No readings")
            return
        gyro = ", ".join(f"{n:.1f}" for n in s.gyro)
        batt = f"   •   Battery {self.battery}%" if self.battery is not None else ""
        self.raw.setText(f"Gyro {gyro} °/s   •   Pad {s.touch}\n"
                         f"Buttons {s.buttons:05b}   •   Last action {self.action}{batt}")

    def toggle(self):
        self.mode = not self.mode
        if self.engine:
            self.engine.presenting = self.mode
            self.engine.clear_motion()
        self.refresh()

    def reset(self):
        if self.engine:
            self.engine.calibrate()

    def about(self):
        QMessageBox.information(self, "About DayPointer",
                                "DayPointer\n\nCopyright (c) 2026 Arne Zellentin\n\n"
                                "GNU GPL-3.0-or-later. This program comes with ABSOLUTELY NO "
                                "WARRANTY; for details see the LICENSE file or\n"
                                "https://www.gnu.org/licenses/gpl-3.0.html")

    def start(self, test):
        address = self.address.currentText().strip().upper()
        if not MAC.fullmatch(address):
            QMessageBox.warning(self, "Controller", "Choose or paste a Bluetooth MAC address.")
            return
        self.stop()
        self.pending = (address, test)
        self.state.setText("Starting…")

    def connect_device(self, address, test):
        self.pending = False
        self.conn = "searching"
        bindings = {k: b.currentText() for k, b in self.bind.items()}
        x, y = [b.isChecked() for b in self.inv]
        pc = self.pad_clutch.isChecked()
        speed, dead, ctol = self.speed.value(), self.dead.value(), self.ctol.value()
        for k, v in dict(bindings, address=address, X=x, Y=y, speed=speed,
                         dead=dead, ctol=ctol, pad_clutch=pc,
                         axis=self.axis.currentText()).items():
            self.store.setValue(k, v)
        self.testing = test
        self.action = "—"
        if not test:
            self.output = Output()
        try:
            bias = [float(v) for v in str(self.store.value("bias", "")).split(",") if v.strip()]
        except ValueError:
            bias = []
        self.engine = Engine(self.send, bindings, self.mode, speed, dead,
                             1 + self.axis.currentIndex(), x, y,
                             tol=ctol, bias=bias if len(bias) == 3 else None,
                             pad_clutch=pc)
        self.events = queue.SimpleQueue()
        self.cancel = threading.Event()
        self.thread = threading.Thread(target=worker, args=(address, self.events, self.cancel),
                                       daemon=True)
        self.thread.start()

    def send(self, action, value):
        if self.output:
            self.output.send(action, value)
        if value:
            self.action = action + (" " + str(value) if action == "move" else "")

    def stop(self):
        self.pending = False
        self.conn = "idle"
        if self.thread:
            self.cancel.set()
        if self.output:
            self.output.close()
        self.engine = self.output = None
        self.battery = self.last_sample = None
        self.state.setText("Stopped")
        self.redraw()
        self.refresh()

    def poll(self):
        try:
            if self.pending and not (self.thread and self.thread.is_alive()):
                self.connect_device(*self.pending)
            if self.engine:
                self.drain()
        except Exception as exc:
            self.stop()
            self.state.setText(f"Stopped • {type(exc).__name__}: {exc}")
            self.refresh()
            self.reveal()

    def drain(self):
        e = self.engine
        now = time.monotonic()
        old = self.state.text()
        prefix = "Inspect only" if self.testing else "Live"
        for _ in range(100):
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            if event[0] == "error":
                raise RuntimeError(event[1])
            if event[0] == "status":
                e.release()
                self.conn = event[1]
                self.state.setText(prefix + " • " + event[2])
                continue
            if event[0] == "battery":
                self.battery = event[1]
                self.redraw()
                self.refresh()
                continue
            _, stamp, sample = event
            if now - stamp > .25:
                continue
            e.feed(sample, stamp)
            status = "Ready" if e.ready else "Hold still to calibrate"
            self.state.setText(prefix + " • " + status)
            if e.ready:
                sig = ",".join(f"{b:.2f}" for b in e.bias)
                if sig != self.bias_sig:
                    self.bias_sig = sig
                    self.store.setValue("bias", sig)
            self.last_sample = sample
            self.redraw()
        if e.last is not None and now - e.last > .35:
            e.release()
            self.state.setText(prefix + " • No packets • wake controller")
        if self.mode != e.presenting or old != self.state.text():
            self.mode = e.presenting
            self.refresh()

    def activate(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.reveal()

    def reveal(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        if self.tray.isSystemTrayAvailable():
            event.ignore()
            self.hide()
        else:
            self.quit()

    def quit(self):
        self.stop()
        QApplication.quit()


def saved_address():
    """Read the saved address from Qt's INI file without a QApplication."""
    conf = os.path.join(os.getenv("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                        "DayPointer/DayPointer.conf")
    try:
        with open(conf, encoding="utf-8") as f:
            match = re.search(r"(?m)^address=(\S+)", f.read())
    except OSError:
        return ""
    return match.group(1) if match else ""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect", action="store_true", help="disable virtual input")
    parser.add_argument("--diagnose", action="store_true", help="print hints and exit")
    parser.add_argument("--no-start", action="store_true",
                        help="wait for an explicit start even if configured")
    args = parser.parse_args()
    if args.diagnose:
        diagnose(args.inspect, saved_address())
        sys.exit(0)
    # XDG_RUNTIME_DIR (/run/user/$UID) clears at logout; config dir is the fallback.
    runtime = os.getenv("XDG_RUNTIME_DIR")
    if runtime and os.access(runtime, os.W_OK):
        lock_path = os.path.join(runtime, "daypointer.lock")
    else:
        lock_dir = os.path.join(os.getenv("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                                "DayPointer")
        os.makedirs(lock_dir, exist_ok=True)
        lock_path = os.path.join(lock_dir, "daypointer.lock")
    lock = QLockFile(lock_path)
    if not lock.tryLock(0):
        print("daypointer: another instance is running", file=sys.stderr)
        sys.exit(1)
    app = QApplication([])
    autostart = not args.no_start
    # SIGINT via quit() rather than KeyboardInterrupt: an exception raised
    # inside a C++-invoked slot aborts instead of unwinding app.exec().
    interrupted = []

    def on_sigint(*_):
        interrupted.append(True)
        app.quit()

    signal.signal(signal.SIGINT, on_sigint)
    panel = Panel(args.inspect, autostart=autostart)
    if not (autostart and QSystemTrayIcon.isSystemTrayAvailable()):
        panel.show()
    diagnose(args.inspect, panel.store.value("address", ""))
    status = 0
    try:
        app.exec()
    except KeyboardInterrupt:
        status = 130
    panel.stop()
    if panel.thread:
        panel.thread.join(2)
    sys.exit(130 if interrupted else status)
