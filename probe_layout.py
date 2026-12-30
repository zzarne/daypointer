#!/usr/bin/env python3
"""Print window geometry around a combo-row rebuild.

Runs on a throwaway config (host ini untouched) with the real QPA
platform; prints geometry over several event-loop spins so a squashed,
late or merely stale resize can be told apart. Run on the host:

    python3 probe_layout.py
"""
import os
import tempfile
import time

with tempfile.TemporaryDirectory() as home:
    os.environ.update(XDG_CONFIG_HOME=home, HOME=home)
    from daypointer import QApplication, Panel

    app = QApplication([])
    print("platform:", app.platformName())
    panel = Panel(True)
    panel.show()
    for _ in range(3):
        app.processEvents()
    print("shown:      ", panel.size(), panel.geometry(),
          "min:", panel.minimumSize())

    panel.store.setValue("Profile 1/010001", "Right click")
    panel.store.setValue("Profile 1/011001", "Off")
    panel.profiles.append("Profile 1")
    panel.profile = "Profile 1"
    panel.apply_profile("Profile 1")
    for i in range(10):
        app.processEvents()
        time.sleep(0.06)  # let the 150/400 ms retries fire
        print(f"spin {i}:      ", panel.size(), panel.geometry(),
              "min:", panel.minimumSize())

    panel.combo_deleted("010001")
    panel.combo_deleted("011001")
    for i in range(5):
        app.processEvents()
        time.sleep(0.06)
        print(f"shrink {i}:    ", panel.size(), panel.geometry(),
              "min:", panel.minimumSize())

    # Simulate a squash below the minimum (stale configure or user drag):
    # resizeEvent must re-assert, keeping the wider dimension.
    panel.resize(420, panel.minimumSize().height() - 40)
    for i in range(3):
        app.processEvents()
        time.sleep(0.06)
        print(f"squash {i}:    ", panel.size(), panel.geometry(),
              "min:", panel.minimumSize())
