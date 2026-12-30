# SPDX-FileCopyrightText: 2026 Arne Zellentin
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline desktop and virtual event smoke tests. Uses no real devices."""
import os
import tempfile
import time
from unittest.mock import patch

with tempfile.TemporaryDirectory() as home:
    os.environ.update(QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=home, HOME=home)
    from daypointer import QApplication, Panel, QMessageBox
    from devices import Output
    from engine import Sample
    from evdev import ecodes as e
    app = QApplication([])
    panel = Panel(True)
    panel.show()
    app.processEvents()
    with patch("daypointer.worker"), patch("daypointer.Output") as output:
        panel.address.setEditText("11:22:33:44:55:66")
        panel.start(True)
        panel.poll()
        panel.events.put(("status", "connected", "Connected"))
        for i, mask in enumerate([0, 2, 0, 8]):
            panel.events.put(("sample", time.monotonic(), Sample(i, (0,0,0), (0,0), mask)))
        panel.poll()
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
        panel.store.setValue("Mouse/000010", "KEY_SPACE")
        panel.apply_profile("Mouse")
        assert panel.engine.combos == {2: "KEY_SPACE"}
        assert "Combos (1)" in panel.combos_layout.itemAt(0).widget().text()
        assert panel.combo_boxes["000010"].currentText() == "KEY_SPACE"
        panel.apply_profile("Presenter")
        assert not panel.engine.combos
        panel.apply_profile("Mouse")
        app.processEvents()  # deferred minimum updates land
        panel.resize(panel.width(), panel.minimumSize().height() - 40)
        assert panel.height() >= panel.minimumSize().height()
        panel.add_tab.click()
        assert panel.profile == "Profile 1" and panel.tabs.count() == 3
        with patch("daypointer.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Yes):
            panel.delete_profile("Profile 1")
        assert panel.profile == "Mouse" and panel.tabs.count() == 2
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
    assert 'config_version=2' in text and 'profile_order="Mouse,Presenter"' in text
    assert "[Presenter]" in text and "clutch_gyro=true" in text
    del panel
    print("Qt, simulated notifications, bindings and mocked uinput OK")
