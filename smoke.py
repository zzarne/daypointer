# SPDX-FileCopyrightText: 2026 Arne Zellentin
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline desktop and virtual event smoke tests. Uses no real devices."""
import os
import tempfile
import time
from unittest.mock import patch

with tempfile.TemporaryDirectory() as home:
    os.environ.update(QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=home, HOME=home)
    from daypointer import QApplication, Panel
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
        assert not panel.mode and panel.action == "PageDown"
        panel.change.trigger()
        assert panel.engine.presenting
        panel.stop()
        output.assert_not_called()
    with patch("evdev.UInput") as ui:
        out = Output()
        out.send("PageDown", True)
        out.keyboard.write.assert_called_with(e.EV_KEY, e.KEY_PAGEDOWN, 1)
        out.send("move", (12, -9))
        out.pointer.write.assert_called_with(e.EV_REL, e.REL_Y, -9)
        out.close()
    panel.store.sync()
    del panel
    print("Qt, simulated notifications, bindings and mocked uinput OK")
