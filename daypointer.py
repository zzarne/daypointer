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

from PyQt6 import sip
from PyQt6.QtCore import QLockFile, QPointF, QSettings, QTimer, QSize, Qt
from PyQt6.QtGui import (QColor, QFontDatabase, QIcon, QPainter, QPen,
                         QPolygonF, QPixmap)
from PyQt6.QtWidgets import (QApplication, QWidget, QLabel, QPushButton, QComboBox,
                             QCheckBox, QFormLayout, QHBoxLayout, QVBoxLayout,
                             QTabBar, QGroupBox, QSystemTrayIcon, QMenu,
                             QDoubleSpinBox, QMessageBox, QInputDialog, QDialog)
from devices import Output, worker, diagnose, MAC
from engine import Engine, ACTIONS, DEFAULT, MOUSE, BUTTONS, combined

LOW = 20  # battery percent at which the tray icon shows a low badge
BIND_TIPS = {
    "Pad": "Pad press: hold = left button including drag; pad swipe = fine movement.",
    "Home": "Home tap cycles profiles; hold 0.75 s freezes and relearns the gyro bias.",
    "App": "Clutch (dash): gates pointing per Clutch gyro / Clutch pad swipe.",
    "Volume +": "Previous slide (KEY_PAGEUP) by default.",
    "Volume -": "Next slide (KEY_PAGEDOWN) by default.",
}
CONFIG_VERSION = 2  # ini without this exact version is refused and reseeded
SHORT = {"held": "OS holds", "searching": "Searching", "connected": "Connected"}


def icon(letter, color, battery=None):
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
    p.drawText(0, 0, 64, 64, 132, letter)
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
    elif kind == "plus":
        pen.setWidthF(2.4)
        p.setPen(pen)
        p.drawLine(QPointF(c - 6.0, c), QPointF(c + 6.0, c))
        p.drawLine(QPointF(c, c - 6.0), QPointF(c, c + 6.0))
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


class ComboDialog(QDialog):
    """Records a combination and closes itself when the keys are released.

    The two-second recording starts with the first press; the detected names
    are shown live. When the clock expires the combination locks, its names
    are shown, and releasing the keys finishes the dialog without an OK
    click.
    Masks already defined, and single buttons except the virtual Upside, are
    rejected with a hint. Cancel aborts.
    """

    def __init__(self, panel, parent=None):
        super().__init__(parent)
        self.panel = panel
        self.acc = 0
        self.started = False
        self.locked = False
        self.cancelled = False
        self.result_mask = 0
        self.setWindowTitle("Add combo")
        layout = QVBoxLayout(self)
        self.hint = QLabel("Press the members within two seconds — the first "
                           "press starts the clock and detected names are "
                           "shown live. The combination locks when the clock "
                           "expires; release the keys to finish. Virtual "
                           "Upside counts. Masks already defined, and single "
                           "buttons except Upside, are rejected.")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.live = QLabel()
        self.live.setWordWrap(True)
        layout.addWidget(self.live)
        row = QHBoxLayout()
        row.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.cancel)
        row.addWidget(cancel)
        layout.addLayout(row)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(50)

    def tick(self):
        mask = self.panel.engine.buttons if self.panel.engine else 0
        self.live.setText("Detected: " + (" + ".join(self.panel.button_names(mask))
                                          or "none"))
        if not self.locked:
            if not mask:
                return
            if not self.started:
                self.started = True
                QTimer.singleShot(2000, self.lock_in)
            self.acc |= mask
        elif not mask:
            self.accept()  # keys released after the lock

    def lock_in(self):
        self.locked = True
        mask = self.acc if self.started else 0
        self.result_mask = mask
        existing = {int(k, 2) for k in self.panel.combo_masks()}
        upside = 1 << (len(BUTTONS) - 1)
        if mask in existing:
            self.cancelled = True
            self.hint.setText(self.panel.combo_label(f"{mask:0{len(BUTTONS)}b}")
                              + " already defined.\nRelease the keys to close.")
        elif bin(mask).count("1") == 1 and mask != upside:
            self.cancelled = True
            self.hint.setText("Single buttons except virtual Upside are\n"
                              "set in the bindings above.\nRelease to close.")
        else:
            self.hint.setText("Locked: " + (" + ".join(self.panel.button_names(mask))
                                            or "none")
                              + "\nRelease the keys to finish.")

    def cancel(self):
        self.timer.stop()
        self.cancelled = True
        self.reject()

class Panel(QWidget):
    def __init__(self, inspect=False, autostart=True, debug=False):
        super().__init__()
        self.setWindowTitle("DayPointer")
        self.setMinimumWidth(420)
        self.debug = debug
        self.mute = False
        self.store = QSettings("DayPointer", "DayPointer")
        self.engine = self.output = self.thread = None
        self.pending = False
        self.conn = "idle"
        self.battery = None
        self.status = ("", "")
        self.last_sample = None
        self.testing = False
        self.load_profiles()
        self.migrate_combos()
        self.bias_sig = str(self.store.value("bias", ""))
        if autostart:
            address = self.store.value("address", "").strip().upper()
            if MAC.fullmatch(address):
                self.pending = (address, inspect)
        self.form = QFormLayout(self)
        self.state = QLabel("Pair in Bluetooth settings, then choose a controller.")
        self.state.setToolTip("Connection state and battery; line two carries details.")
        self.state.setWordWrap(True)
        self.state.setTextFormat(Qt.TextFormat.PlainText)
        # Reserve exactly two lines: wrapping or message changes must not shift
        # the form below (same for the readings label).
        self.state.setFixedHeight(2 * self.state.fontMetrics().lineSpacing())
        self.form.addRow(self.state)
        profiles = QGroupBox("Profiles")
        pf = QFormLayout(profiles)
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(self.tab_menu)
        self.tabs.currentChanged.connect(self.tab_clicked)
        self.add_tab = QPushButton()
        self.add_tab.setIcon(tool_icon("plus"))
        self.add_tab.setIconSize(QSize(20, 20))
        self.add_tab.setToolTip("Add profile")
        self.add_tab.setFixedSize(QSize(32, 32))
        self.add_tab.clicked.connect(self.add_profile)
        row = QHBoxLayout()
        row.addWidget(self.tabs)
        row.addWidget(self.add_tab)
        row.addStretch()
        pf.addRow(row)
        self.rebuild_tabs()
        self.bind = {}
        for name, default in DEFAULT.items():
            box = QComboBox()
            box.addItems(ACTIONS)
            box.setCurrentText(default)
            pf.addRow(name, box)
            if BIND_TIPS.get(name):
                self.label_tip(pf, BIND_TIPS[name])
            self.bind[name] = box
        self.load_bindings(self.profile)
        self.clutch_gyro = QCheckBox("Clutch gyro")
        self.clutch_gyro.setToolTip(
            "Hold the clutch binding to gate pointing: on = gyro live while "
            "held, frozen while released; off = live while released, frozen "
            "while held.")
        self.clutch_gyro.setChecked(
            bool(self.store.value(f"{self.profile}/clutch_gyro", False, type=bool)))
        self.clutch_gyro.toggled.connect(self.settings_changed)
        self.pad_clutch = QCheckBox("Clutch pad swipe")
        self.pad_clutch.setToolTip(
            "Gate pad-swipe movement by the clutch: on = swipes move only "
            "while the clutch binding is held; off = swipes move freely.")
        self.pad_clutch.setChecked(
            bool(self.store.value(f"{self.profile}/pad_clutch", False, type=bool)))
        self.pad_clutch.toggled.connect(self.settings_changed)
        self.clutch_upright = QCheckBox("Clutch upright")
        self.clutch_upright.setToolTip(
            "Treat upside-down as a second held clutch: mouse mode freezes "
            "the gyro while upside down, presenter mode moves. Upside "
            "combos are unaffected.")
        self.clutch_upright.setChecked(
            bool(self.store.value(f"{self.profile}/clutch_upright", False, type=bool)))
        self.clutch_upright.toggled.connect(self.settings_changed)
        pr = QHBoxLayout()
        pr.addWidget(self.clutch_gyro)
        pr.addWidget(self.pad_clutch)
        pr.addWidget(self.clutch_upright)
        pr.addStretch()
        reset_btn = QPushButton("Reset bindings")
        reset_btn.clicked.connect(self.defaults)
        pr.addWidget(reset_btn)
        pf.addRow(pr)
        self.combos_box = QGroupBox()
        self.combos_layout = QVBoxLayout(self.combos_box)
        pf.addRow(self.combos_box)
        self.combo_boxes = {}
        self.refresh_combo_rows()
        self.form.addRow(profiles)
        general = QGroupBox("General")
        gf = QFormLayout(general)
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
        gf.addRow("Bluetooth address", row)
        self.label_tip(gf, "Controller MAC address; the reload button lists paired devices.")
        self.speed = self.spin("Speed (px/°)", "speed", 24, 1, 100, gf,
                               tip="Pointer pixels per degree of gyro rotation.")
        self.dead = self.spin("Dead zone (°/s)", "dead", 1.5, 0, 12, gf,
                              tip="Gyro below this rate counts as still: removes drift and jitter.")
        self.ctol = self.spin("Calibration tol (°/s)", "ctol", 4, 2, 16, gf,
                              tip="How still the hold-still calibration window must "
                                  "be to accept a new gyro bias.")
        self.axis = QComboBox()
        self.axis.addItems(["Y", "Z"])
        self.axis.setCurrentText(self.store.value("axis", "Y"))
        self.axis.setToolTip("Which gyro axis drives horizontal pointer movement.")
        gf.addRow("Yaw axis", self.axis)
        self.label_tip(gf, self.axis.toolTip())
        self.inv = []
        for axis in "XY":
            box = QCheckBox("Reverse gyro " + axis)
            box.setToolTip(f"Reverse gyro {axis}: flip the device axis when the "
                           "pointer runs backwards.")
            box.setChecked(self.store.value(axis, False, type=bool))
            self.inv.append(box)
        gf.addRow(*self.inv)
        gr = QHBoxLayout()
        gr.addStretch()
        rec = QPushButton("Recalibrate")
        rec.clicked.connect(self.reset)
        gr.addWidget(rec)
        gf.addRow(gr)
        for box in self.bind.values():
            box.currentTextChanged.connect(self.settings_changed)
        for box in (self.speed, self.dead, self.ctol):
            box.valueChanged.connect(self.settings_changed)
        self.axis.currentTextChanged.connect(self.settings_changed)
        for box in self.inv:
            box.toggled.connect(self.settings_changed)
        self.address.editTextChanged.connect(self.settings_changed)
        self.form.addRow(general)
        self.raw = QLabel("No readings")
        self.raw.setToolTip("Gyro, pad and button mask (fixed pitch) plus the last action.")
        self.raw.setWordWrap(True)
        # Fixed pitch: the padded readings are only pixel-stable in it
        # (proportional fonts make spaces narrower than a minus sign).
        self.raw.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.raw.setTextFormat(Qt.TextFormat.PlainText)
        self.raw.setFixedHeight(2 * self.raw.fontMetrics().lineSpacing())
        self.form.addRow(self.raw)
        self.run = None
        run_row = QHBoxLayout()

        def add(title, fn):
            button = QPushButton(title)
            button.clicked.connect(fn)
            run_row.addWidget(button)
            return button

        add("Inspect", lambda: self.start(True))
        if inspect:
            add("Stop", self.stop)
        else:
            self.run = add("Start", self.toggle_run)
        add("Quit", self.quit)
        add("About", self.about)
        self.form.addRow(run_row)
        self.tray = QSystemTrayIcon(self)
        self.menu = QMenu(self)
        self.menu.addAction("Settings", self.reveal)
        self.menu.addAction("Next profile", self.cycle_profile)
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

    @staticmethod
    def label_tip(form, tip):
        """Tooltip for the label of the row just added."""
        item = form.itemAt(form.rowCount() - 1, QFormLayout.ItemRole.LabelRole)
        if item is not None and item.widget():
            item.widget().setToolTip(tip)

    def spin(self, label, name, default, low, high, form=None, tip=""):
        box = QDoubleSpinBox()
        box.setRange(low, high)
        box.setSingleStep(.5)
        box.setValue(self.store.value(name, default, type=float))
        (form or self.form).addRow(label, box)
        if tip:
            box.setToolTip(tip)
            self.label_tip(form or self.form, tip)
        return box

    def row(self, *items, form=None):
        layout = QHBoxLayout()
        for title, fn in items:
            button = QPushButton(title)
            button.clicked.connect(fn)
            layout.addWidget(button)
        (form or self.form).addRow(layout)

    # -- Profiles ---------------------------------------------------------

    def load_profiles(self):
        """Read the profile list; an ini without our version seeds fresh."""
        order = [n for n in str(self.store.value("profile_order", "")).split(",") if n]
        if self.store.value("config_version", type=int) != CONFIG_VERSION or not order:
            self.profiles = ["Mouse", "Presenter"]
            self.profile = "Mouse"
            self.store.setValue("config_version", CONFIG_VERSION)
            for name, gyro in (("Mouse", False), ("Presenter", True)):
                for key, value in DEFAULT.items():
                    self.store.setValue(f"{name}/{key}", value)
                self.store.setValue(f"{name}/clutch_gyro", gyro)
                self.store.setValue(f"{name}/pad_clutch", False)
                self.store.setValue(f"{name}/clutch_upright", False)
            self.save_order()
        else:
            self.profiles = order
            current = str(self.store.value("profile", ""))
            self.profile = current if current in order else order[0]

    def save_order(self):
        self.store.setValue("profile_order", ",".join(self.profiles))
        self.store.setValue("profile", self.profile)

    @staticmethod
    def clean_name(text):
        name = re.sub(r"\s+", " ", text).strip()[:16]
        return "" if not name or "/" in name or "," in name else name

    def rebuild_tabs(self):
        self.tabs.blockSignals(True)
        while self.tabs.count():
            self.tabs.removeTab(0)
        for name in self.profiles:
            self.tabs.addTab(name)
        self.tabs.setCurrentIndex(self.profiles.index(self.profile))
        self.tabs.blockSignals(False)

    def tab_clicked(self, index):
        if index == len(self.profiles):
            self.add_profile()
        elif index != self.profiles.index(self.profile):
            self.apply_profile(self.profiles[index])

    def tab_menu(self, pos):
        index = self.tabs.tabAt(pos)
        menu = QMenu(self)
        if index < 0 or index == len(self.profiles):
            menu.addAction("Add profile", self.add_profile)
        else:
            name = self.profiles[index]
            menu.addAction("Rename", lambda: self.rename_profile(name))
            menu.addAction("Delete", lambda: self.delete_profile(name))
        menu.exec(self.tabs.mapToGlobal(pos))

    def button_names(self, mask):
        """Member names for a mask, MSB-first and abbreviated to fit."""
        return [("Vol" + BUTTONS[i][len("Volume "):]
                 if BUTTONS[i].startswith("Volume ") else BUTTONS[i])
                for i in range(len(BUTTONS) - 1, -1, -1) if mask & (1 << i)]

    def combo_label(self, key):
        return f"{key} ({' + '.join(self.button_names(int(key, 2)))})"

    def refresh_add_combo(self):
        connected = self.conn == "connected"
        self.add_combo_btn.setText("Add combo" if connected
                                   else "Add combo (connect first)")
        self.add_combo_btn.setEnabled(connected)

    def refresh_combo_rows(self):
        olds = []
        while self.combos_layout.count():
            olds.append(self.combos_layout.takeAt(0))
        for item in olds:
            obj = item.widget() or item.layout()
            obj.setParent(None)
            sip.delete(obj)
        # Row widgets are parented to the group box, not to its layouts;
        # deleting a layout leaves them orphaned and they repaint over the
        # fresh rows.
        for widget in self.combos_box.findChildren(QWidget):
            if not sip.isdeleted(widget):
                sip.delete(widget)
        self.combo_boxes = {}
        keys = self.combo_masks()
        self.combos_layout.addWidget(QLabel(f"Combos ({len(keys)})"))
        for key in keys:
            box = QComboBox()
            box.addItems(ACTIONS)
            box.setCurrentText(
                self.store.value(f"{self.profile}/{key}", "Off"))
            box.currentTextChanged.connect(lambda _=None, k=key: self.combo_saved(k))
            self.combo_boxes[key] = box
            minus = QPushButton("−")
            minus.setFixedWidth(32)
            minus.clicked.connect(lambda _=False, k=key: self.combo_deleted(k))
            lab = QLabel(self.combo_label(key))
            lab.setMinimumWidth(200)
            row = QHBoxLayout()
            row.addWidget(lab)
            row.addWidget(box)
            row.addWidget(minus)
            self.combos_layout.addLayout(row)
        self.add_combo_btn = QPushButton()
        self.add_combo_btn.clicked.connect(self.add_combo)
        self.combos_layout.addWidget(self.add_combo_btn)
        self.refresh_add_combo()
        # Wayland: no min-size contract; Qt's own enforcement of the raised
        # minimum races the stale configure and gets snapped back. Update the
        # minimum on the next turn (the cached hint lags the fresh rows);
        # resizeEvent then re-asserts on every squash, so no fixed delay is
        # needed.
        QTimer.singleShot(0, lambda: self.setMinimumSize(self.minimumSizeHint()))

    def combo_saved(self, key):
        self.store.setValue(f"{self.profile}/{key}",
                            self.combo_boxes[key].currentText())
        if self.engine:
            self.engine.combos = self.load_combos(self.profile)

    def combo_deleted(self, key):
        self.store.remove(f"{self.profile}/{key}")
        if self.engine:
            self.engine.combos = self.load_combos(self.profile)
        self.refresh_combo_rows()

    def add_combo(self):
        dialog = ComboDialog(self, self)
        self.mute = True  # recording must not write uevents
        dialog.exec()
        self.mute = False
        if dialog.cancelled:
            return
        mask = dialog.result_mask
        if not mask:
            QMessageBox.warning(self, "Add combo",
                                "No combination held (and running?).")
            return
        key = f"{mask:0{len(BUTTONS)}b}"
        self.store.setValue(f"{self.profile}/{key}", "Off")
        if self.engine:
            self.engine.combos = self.load_combos(self.profile)
        QMessageBox.information(self, "Add combo",
                                f"Combo {key} (Off) added to {self.profile}.")
        self.refresh_combo_rows()

    def add_profile(self):
        used = {p.casefold() for p in self.profiles}
        n = 1
        while f"Profile {n}".casefold() in used:
            n += 1
        name = f"Profile {n}"
        for key, value in DEFAULT.items():
            self.store.setValue(f"{name}/{key}", value)
        self.store.setValue(f"{name}/clutch_gyro", False)
        self.store.setValue(f"{name}/pad_clutch", False)
        self.store.setValue(f"{name}/clutch_upright", False)
        self.profiles.append(name)
        self.profile = name
        self.save_order()
        self.apply_profile(name)

    def rename_profile(self, name):
        text, ok = QInputDialog.getText(self, "Rename profile", "New name:", text=name)
        if not ok:
            return
        new = self.clean_name(text)
        if not new or any(new.casefold() == p.casefold() and p != name
                          for p in self.profiles):
            QMessageBox.warning(self, "Rename profile",
                                "Empty, duplicate or invalid name (no / or ,).")
            return
        for key in DEFAULT:
            self.store.setValue(f"{new}/{key}", self.store.value(f"{name}/{key}", DEFAULT[key]))
        self.store.setValue(f"{new}/clutch_gyro",
                            self.store.value(f"{name}/clutch_gyro", False, type=bool))
        self.store.setValue(f"{new}/pad_clutch",
                            self.store.value(f"{name}/pad_clutch", False, type=bool))
        self.store.setValue(f"{new}/clutch_upright",
                            self.store.value(f"{name}/clutch_upright", False, type=bool))
        for key in self.combo_keys(name):
            self.store.setValue(f"{new}/{key}", self.store.value(f"{name}/{key}"))
        for key in [*self.combo_keys(name), *DEFAULT, "clutch_gyro", "pad_clutch",
                    "clutch_upright"]:
            self.store.remove(f"{name}/{key}")
        self.profiles[self.profiles.index(name)] = new
        if self.profile == name:
            self.profile = new
        self.save_order()
        self.apply_profile(self.profile)

    def delete_profile(self, name):
        if len(self.profiles) == 1:
            QMessageBox.information(self, "Delete profile", "The last profile stays.")
            return
        if QMessageBox.question(self, "Delete profile", f"Delete '{name}'?",
                                QMessageBox.StandardButton.Yes
                                | QMessageBox.StandardButton.No) \
                != QMessageBox.StandardButton.Yes:
            return
        for key in [*DEFAULT, "clutch_gyro", "pad_clutch"]:
            self.store.remove(f"{name}/{key}")
        self.profiles.remove(name)
        if self.profile == name:
            self.profile = self.profiles[0]
        self.save_order()
        self.apply_profile(self.profile)

    def cycle_profile(self):
        index = self.profiles.index(self.profile)
        self.apply_profile(self.profiles[(index + 1) % len(self.profiles)])

    def apply_profile(self, name):
        """Switch the active profile: flush held keys, reload, retune engine."""
        if name not in self.profiles:
            return
        self.save_bindings()
        self.profile = name
        self.store.setValue("profile", name)
        # Reload the toggles before load_bindings: its currentTextChanged
        # fires settings_changed, which would otherwise mirror the outgoing
        # profile's toggle state over the incoming profile's keys.
        self.clutch_gyro.blockSignals(True)
        self.clutch_gyro.setChecked(
            bool(self.store.value(f"{name}/clutch_gyro", False, type=bool)))
        self.pad_clutch.blockSignals(True)
        self.pad_clutch.setChecked(
            bool(self.store.value(f"{name}/pad_clutch", False, type=bool)))
        self.clutch_upright.blockSignals(True)
        self.clutch_upright.setChecked(
            bool(self.store.value(f"{name}/clutch_upright", False, type=bool)))
        self.clutch_gyro.blockSignals(False)
        self.pad_clutch.blockSignals(False)
        self.clutch_upright.blockSignals(False)
        self.load_bindings(name)
        engine = self.engine
        if engine:
            engine.bindings = {k: self.store.value(f"{name}/{k}", DEFAULT[k])
                               for k in DEFAULT}
            engine.clutch_gyro = self.clutch_gyro.isChecked()
            engine.pad_clutch = self.pad_clutch.isChecked()
            engine.clutch_upright = self.clutch_upright.isChecked()
            engine.combos = self.load_combos(name)
            # Flush held mouse keys without release()'s disarm/wake reset.
            for action in list(engine.down):
                if action in MOUSE:
                    engine.emit(action, False)
            engine.down.clear()
            engine.hold = engine.last = engine.tick = None
            engine.clear_motion()
        self.rebuild_tabs()
        # The row set is the union of all profiles' masks; switching usually
        # leaves it alone and only swaps the actions in place.
        if self.combo_masks() == sorted(self.combo_boxes):
            for key, box in self.combo_boxes.items():
                box.blockSignals(True)
                box.setCurrentText(
                    self.store.value(f"{self.profile}/{key}", "Off"))
                box.blockSignals(False)
        else:
            self.refresh_combo_rows()
        self.refresh()

    def load_bindings(self, name):
        for key, box in self.bind.items():
            box.setCurrentText(self.store.value(f"{name}/{key}", DEFAULT[key]))

    def combo_keys(self, name):
        """The profile's own <mask> keys."""
        self.store.beginGroup(name)
        keys = [k for k in self.store.childKeys() if re.fullmatch(r"[01]+", k)]
        self.store.endGroup()
        return keys

    def combo_masks(self):
        """Union of combo masks across all profiles (plus stray top-level)."""
        masks = set()
        for full in self.store.allKeys():
            group, _, key = full.rpartition("/")
            if (not group or group in self.profiles) \
                    and re.fullmatch(r"[01]+", key):
                masks.add(key)
        return sorted(masks)

    def load_combos(self, name):
        """{mask int -> action} from the profile's <mask>=<action> keys."""
        return {int(k, 2): self.store.value(f"{name}/{k}")
                for k in self.combo_keys(name)}

    def migrate_combos(self):
        """Stray top-level <mask> keys (global-combos experiment) join every
        profile; per-profile values win. They are then removed."""
        for mask in [k for k in self.store.allKeys()
                     if "/" not in k and re.fullmatch(r"[01]+", k)]:
            value = self.store.value(mask)
            for name in self.profiles:
                if not self.store.contains(f"{name}/{mask}"):
                    self.store.setValue(f"{name}/{mask}", value)
            self.store.remove(mask)

    def save_bindings(self):
        for key, box in self.bind.items():
            self.store.setValue(f"{self.profile}/{key}", box.currentText())

    def settings_changed(self, *_):
        """Mirror widgets to store and engine; everything except the address."""
        self.save_bindings()
        self.store.setValue(f"{self.profile}/clutch_gyro", self.clutch_gyro.isChecked())
        self.store.setValue(f"{self.profile}/pad_clutch", self.pad_clutch.isChecked())
        self.store.setValue(f"{self.profile}/clutch_upright", self.clutch_upright.isChecked())
        x, y = [box.isChecked() for box in self.inv]
        self.store.setValue("X", x)
        self.store.setValue("Y", y)
        self.store.setValue("speed", self.speed.value())
        self.store.setValue("dead", self.dead.value())
        self.store.setValue("ctol", self.ctol.value())
        self.store.setValue("axis", self.axis.currentText())
        self.store.setValue("address", self.address.currentText())
        engine = self.engine
        if engine:
            engine.bindings = {k: b.currentText() for k, b in self.bind.items()}
            engine.clutch_gyro = self.clutch_gyro.isChecked()
            engine.pad_clutch = self.pad_clutch.isChecked()
            engine.clutch_upright = self.clutch_upright.isChecked()
            engine.speed = self.speed.value()
            engine.dead = self.dead.value()
            engine.tol = self.ctol.value()
            engine.yaw = 1 + self.axis.currentIndex()
            engine.sign = (1 if x else -1, 1 if y else -1)
        self.refresh()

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
        self.set_status("Open Bluetooth settings manually or use bluetoothctl.", "")

    def paired(self):
        try:
            result = subprocess.run(["bluetoothctl", "devices", "Paired"],
                                    capture_output=True, text=True, timeout=3, check=True)
            addresses = [line.split()[1] for line in result.stdout.splitlines()
                         if line.startswith("Device ") and "daydream" in line.lower()]
            self.address.clear()
            self.address.addItems(addresses)
            if not addresses:
                self.set_status("No paired Daydream by name. Paste its address manually.", "")
                QMessageBox.warning(self, "Paired devices",
                                    "No paired Daydream by name.\nPaste its address manually.")
            elif len(addresses) == 1:
                self.address.setCurrentText(addresses[0])
                self.set_status("Paired Daydream: " + addresses[0], "")
                QMessageBox.information(self, "Paired devices",
                                        "Paired Daydream:\n" + addresses[0])
            else:
                self.set_status("Paired Daydream: " + ", ".join(addresses), "")
                QMessageBox.information(self, "Paired devices",
                                        "Paired Daydream:\n" + "\n".join(addresses))
        except (OSError, subprocess.SubprocessError) as exc:
            self.set_status(str(exc), "")

    def tray_color(self):
        state = self.conn
        if state == "connected" and self.engine is not None and not self.engine.ready:
            state = "calibrating"
        colors = {"idle": "#808080", "searching": "#d0a030", "held": "#c0392b",
                  "calibrating": "#2e86de"}
        return colors.get(state, "#007773" if self.clutch_gyro.isChecked() else "#5b43bd")

    def refresh(self):
        running = bool(self.engine or self.pending)
        if self.run:
            self.run.setText("Stop" if running else "Start")
            self.run.setToolTip("Stop input" if running else "Start input")
        self.refresh_add_combo()
        letter = self.profile[0].upper()
        self.tabs.setCurrentIndex(self.profiles.index(self.profile))
        mark = icon(letter, self.tray_color(), self.battery)
        self.tray.setIcon(mark)
        self.setWindowIcon(mark)
        tip = f"DayPointer • {self.profile} • " + self.state.text()[:90]
        self.tray.setToolTip(tip)

    def set_status(self, prefix, short, detail=""):
        """Line 1 keeps the state short plus the battery; line 2 the detail."""
        self.status = (prefix, short, detail)
        self.render_status()

    def render_status(self):
        prefix, short, detail = self.status
        parts = [p for p in (prefix, short) if p]
        if self.battery is not None:
            parts.append(f"Battery {self.battery}%")
        self.state.setText(" • ".join(parts) + ("\n" + detail if detail else ""))

    def redraw(self):
        s = self.last_sample
        if s is None:
            self.raw.setText("No readings")
            return
        # Fixed-width numbers: the bullets must not shift while the values
        # change. The battery lives on the status line instead.
        gyro = ", ".join(f"{n:6.1f}" for n in s.gyro)
        self.raw.setText(f"Gyro {gyro} °/s   •   Pad {s.touch[0]:2d},{s.touch[1]:2d}\n"
                         f"Buttons {combined(s):0{len(BUTTONS)}b}"
                         f"   •   Last action {self.action}")

    def reset(self):
        if self.engine:
            self.engine.calibrate()

    def about(self):
        QMessageBox.information(self, "About DayPointer",
                                "DayPointer\n\nCopyright (c) 2026 Arne Zellentin\n\n"
                                "GNU GPL-3.0-or-later. This program comes with ABSOLUTELY NO "
                                "WARRANTY; for details see the LICENSE file or\n"
                                "https://www.gnu.org/licenses/gpl-3.0.html")

    def toggle_run(self):
        if self.engine or self.pending:
            self.stop()
        else:
            self.start(False)

    def start(self, test):
        address = self.address.currentText().strip().upper()
        if not MAC.fullmatch(address):
            QMessageBox.warning(self, "Controller", "Choose or paste a Bluetooth MAC address.")
            return
        self.stop()
        self.pending = (address, test)
        self.set_status("Starting…", "")

    def connect_device(self, address, test):
        self.pending = False
        self.conn = "searching"
        self.refresh()
        self.save_bindings()
        gyro = self.clutch_gyro.isChecked()
        pc = self.pad_clutch.isChecked()
        gu = self.clutch_upright.isChecked()
        self.store.setValue(f"{self.profile}/clutch_gyro", gyro)
        self.store.setValue(f"{self.profile}/pad_clutch", pc)
        self.store.setValue(f"{self.profile}/clutch_upright", gu)
        bindings = {k: b.currentText() for k, b in self.bind.items()}
        x, y = [b.isChecked() for b in self.inv]
        speed, dead, ctol = self.speed.value(), self.dead.value(), self.ctol.value()
        for k, v in dict(address=address, X=x, Y=y, speed=speed,
                         dead=dead, ctol=ctol,
                         axis=self.axis.currentText()).items():
            self.store.setValue(k, v)
        self.testing = test
        self.action = "—"
        if not test:
            self.output = Output(self.debug)
        try:
            bias = [float(v) for v in str(self.store.value("bias", "")).split(",") if v.strip()]
        except ValueError:
            bias = []
        self.engine = Engine(self.send, bindings, gyro, speed, dead,
                             1 + self.axis.currentIndex(), x, y,
                             tol=ctol, bias=bias if len(bias) == 3 else None,
                             pad_clutch=pc, combos=self.load_combos(self.profile),
                             clutch_upright=gu)
        self.events = queue.SimpleQueue()
        self.cancel = threading.Event()
        self.thread = threading.Thread(target=worker, args=(address, self.events, self.cancel),
                                       daemon=True)
        self.thread.start()

    def send(self, action, value):
        if self.mute:
            return
        if action == "cycle":
            if value:
                self.cycle_profile()
            return
        if action == "toggle":
            if value:
                self.toggle_window()
            return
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
        self.set_status("Stopped", "")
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
            self.set_status("Stopped", f"{type(exc).__name__}: {exc}")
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
                detail = event[2].split(" • ", 1)[1] if " • " in event[2] else ""
                self.set_status(prefix, SHORT.get(event[1], event[1]), detail)
                self.refresh()  # conn changed: tray colour, add-combo gate
                continue
            if event[0] == "battery":
                self.battery = event[1]
                self.render_status()
                self.refresh()
                continue
            _, stamp, sample = event
            if now - stamp > .25:
                continue
            e.feed(sample, stamp)
            self.set_status(prefix, "Ready" if e.ready else "Calibrating",
                            "" if e.ready else "Hold still")
            if e.ready:
                sig = ",".join(f"{b:.2f}" for b in e.bias)
                if sig != self.bias_sig:
                    self.bias_sig = sig
                    self.store.setValue("bias", sig)
            self.last_sample = sample
            self.redraw()
        if e.last is not None and now - e.last > .35:
            e.release()
            self.set_status(prefix, "No packets", "wake controller")
        if old != self.state.text():
            self.refresh()

    def toggle_window(self):
        self.hide() if self.isVisible() else self.reveal()

    def activate(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            # Toggle: close the settings again when a tray click happens
            # while they are open.
            self.toggle_window()

    def reveal(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Wayland: a stale configure can snap the window back below its
        # minimum; re-assert on every squash instead of guessing delays.
        if self.isVisible():
            w = max(self.width(), self.minimumWidth())
            h = max(self.height(), self.minimumHeight())
            if (w, h) != (self.width(), self.height()):
                self.resize(w, h)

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
    parser.add_argument("--open", action="store_true",
                        help="show the settings window at start")
    parser.add_argument("--debug", action="store_true",
                        help="print every uevent written, one per line")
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
    panel = Panel(args.inspect, autostart=autostart, debug=args.debug)
    if args.open or not (autostart and QSystemTrayIcon.isSystemTrayAvailable()):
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
