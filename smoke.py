# SPDX-FileCopyrightText: 2026 Arne Zellentin
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline desktop and virtual event smoke tests. Uses no real devices."""
import os
import tempfile
import time
from unittest.mock import patch

with tempfile.TemporaryDirectory() as home:
    os.environ.update(QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=home, HOME=home)
    from daypointer import QApplication, Panel, QMessageBox, ComboDialog, QSettings
    from devices import Output
    from engine import Sample
    from evdev import ecodes as e
    app = QApplication([])
    legacy = QSettings("DayPointer", "DayPointer")
    legacy.setValue("Mouse/011001", "Off")  # per-profile combo key
    legacy.setValue("010010", "Off")        # stray top-level combo key
    legacy.sync()
    panel = Panel(True)
    panel.show()
    app.processEvents()
    from PyQt6.QtWidgets import QLabel
    pad_lab = next(w for w in panel.findChildren(QLabel) if w.text() == "Pad")
    assert pad_lab.toolTip() and panel.speed.toolTip() and panel.state.toolTip()
    panel.activate(panel.tray.ActivationReason.Trigger)
    assert not panel.isVisible()
    panel.activate(panel.tray.ActivationReason.Trigger)
    assert panel.isVisible()
    assert panel.bind["Pad"].findText("Toggle config") >= 0
    panel.send("toggle", True)
    assert not panel.isVisible()
    panel.send("toggle", True)
    assert panel.isVisible()
    app.processEvents()
    assert panel.combo_masks() == ["010010", "011001"]
    assert "Mouse/010010" in panel.store.allKeys()  # stray joined the profiles
    with patch("daypointer.worker"), patch("daypointer.Output") as output:
        panel.address.setEditText("11:22:33:44:55:66")
        panel.start(True)
        panel.poll()
        panel.events.put(("status", "connected", "Connected"))
        for i, mask in enumerate([0, 2, 0, 8]):
            panel.events.put(("sample", time.monotonic(), Sample(i, (0,0,0), (0,0), mask)))
        panel.poll()
        panel.events.put(("battery", 42))
        panel.poll()
        assert "Battery 42%" in panel.state.text()
        assert "Battery" not in panel.raw.text()
        assert "Gyro    0.0," in panel.raw.text()  # padded fixed-width
        # Home tap cycles profiles: Mouse -> Presenter (clutch gyro on)
        assert panel.profile == "Presenter" and panel.engine.clutch_gyro
        assert panel.tabs.currentIndex() == 1
        panel.cycle_profile()
        assert panel.profile == "Mouse" and not panel.engine.clutch_gyro
        assert panel.action == "KEY_PAGEDOWN (next slide)"
        panel.speed.setValue(30)
        panel.bind["Pad"].setCurrentText("Right click")
        assert panel.engine.speed == 30
        assert panel.engine.bindings["Pad"] == "Right click"
        panel.bind["Pad"].setCurrentText("Left click")
        panel.pad_clutch.setChecked(True)  # per-profile gating follows the engine
        assert panel.engine.pad_clutch and not panel.engine.clutch_gyro
        panel.pad_clutch.setChecked(False)
        panel.clutch_upright.setChecked(True)
        assert panel.engine.clutch_upright
        panel.clutch_upright.setChecked(False)
        # Switching must not mirror the outgoing profile's toggles over the
        # incoming profile's keys (load_bindings fires settings_changed).
        panel.clutch_gyro.setChecked(True)
        panel.apply_profile("Presenter")
        assert panel.clutch_gyro.isChecked() and not panel.pad_clutch.isChecked()
        panel.pad_clutch.setChecked(True)
        panel.apply_profile("Mouse")
        assert not panel.pad_clutch.isChecked() and panel.clutch_gyro.isChecked()
        assert panel.engine.clutch_gyro and not panel.engine.pad_clutch
        panel.apply_profile("Presenter")
        assert panel.pad_clutch.isChecked() and panel.engine.pad_clutch
        panel.clutch_gyro.setChecked(False)
        panel.apply_profile("Mouse")
        # Action settings follow the profile too: the load_bindings cascade
        # converges, so the mirror never leaves a stale binding behind.
        panel.store.setValue("Presenter/Pad", "Off")
        panel.apply_profile("Presenter")
        assert panel.bind["Pad"].currentText() == "Off"
        assert panel.engine.bindings["Pad"] == "Off"
        panel.apply_profile("Mouse")
        assert panel.bind["Pad"].currentText() == "Left click"
        panel.store.setValue("Mouse/000010", "KEY_SPACE")
        panel.refresh_combo_rows()  # ini changed outside the UI
        assert "Combos (3)" in panel.combos_layout.itemAt(0).widget().text()
        assert panel.combo_boxes["000010"].currentText() == "KEY_SPACE"
        panel.combo_saved("000010")  # the UI save path syncs the engine
        assert panel.engine.combos == {2: "KEY_SPACE", 18: "Off", 25: "Off"}
        panel.apply_profile("Presenter")
        # Rows are the union, actions per profile: same masks, other actions.
        assert sorted(panel.combo_boxes) == ["000010", "010010", "011001"]
        assert panel.combo_boxes["000010"].currentText() == "Off"
        assert panel.engine.combos == {18: "Off"}
        panel.apply_profile("Mouse")
        assert panel.combo_boxes["000010"].currentText() == "KEY_SPACE"
        # Combo recording: live names, lock, release-to-finish, duplicate
        # and single-button rejection (Upside alone excepted).
        dialog = ComboDialog(panel)
        dialog.timer.stop()
        panel.engine.buttons = 0b010001
        dialog.tick()
        assert dialog.started and "Vol+ + Pad" in dialog.live.text()
        dialog.lock_in()
        assert dialog.result_mask == 0b010001 and not dialog.cancelled
        assert "Locked: Vol+ + Pad" in dialog.hint.text()
        panel.engine.buttons = 0
        dialog.tick()  # release finishes without an OK click
        panel.store.setValue("Mouse/010001", "Off")
        dialog2 = ComboDialog(panel)
        dialog2.timer.stop()
        panel.engine.buttons = 0b010001
        dialog2.tick()
        dialog2.lock_in()
        assert dialog2.cancelled and "already defined" in dialog2.hint.text()
        dialog3 = ComboDialog(panel)
        dialog3.timer.stop()
        panel.engine.buttons = 1 << 2  # App alone
        dialog3.tick()
        dialog3.lock_in()
        assert dialog3.cancelled and "bindings" in dialog3.hint.text()
        dialog4 = ComboDialog(panel)
        dialog4.timer.stop()
        panel.engine.buttons = 1 << 5  # virtual Upside alone
        dialog4.tick()
        dialog4.lock_in()
        assert dialog4.result_mask == 1 << 5 and not dialog4.cancelled
        app.processEvents()  # deferred minimum updates land
        panel.resize(panel.width(), panel.minimumSize().height() - 40)
        assert panel.height() >= panel.minimumSize().height()
        panel.add_tab.click()
        assert panel.profile == "Profile 1" and panel.tabs.count() == 3
        with patch("daypointer.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Yes):
            panel.delete_profile("Profile 1")
        assert panel.profile == "Mouse" and panel.tabs.count() == 2
        # Renaming moves the profile's combos, bindings and toggles along.
        panel.clutch_upright.setChecked(True)
        with patch("daypointer.QInputDialog.getText", return_value=("Game", True)):
            panel.rename_profile("Mouse")
        assert "Game/010010" in panel.store.allKeys()
        assert "Mouse/010010" not in panel.store.allKeys()
        assert panel.store.value("Game/clutch_upright", type=bool)
        assert sorted(panel.combo_masks()) == \
            ["000010", "010001", "010010", "011001"]
        panel.add_profile()
        from daypointer import PER_PROFILE
        assert all(f"Profile 1/{k}" in panel.store.allKeys() for k in PER_PROFILE)
        panel.stop()
        output.assert_not_called()
    with patch("evdev.UInput") as ui:
        out = Output()
        out.send("KEY_PAGEDOWN (next slide)", True)
        out.keyboard.write.assert_called_with(e.EV_KEY, e.KEY_PAGEDOWN, 1)
        out.send("move", (12, -9))
        out.pointer.write.assert_called_with(e.EV_REL, e.REL_Y, -9)
        out.close()
    panel.store.sync()
    conf = os.path.join(home, "DayPointer", "DayPointer.conf")
    with open(conf, encoding="utf-8") as f:
        text = f.read()
    assert 'config_version=2' in text and 'profile_order="Game,Presenter,Profile 1"' in text
    assert "[Presenter]" in text and "clutch_gyro=true" in text
    assert "011001=Off" in text and "000010=KEY_SPACE" in text
    assert "clutch_upright=false" in text
    del panel
    print("Qt, simulated notifications, bindings and mocked uinput OK")
