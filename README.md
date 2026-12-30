# DayPointer

A Linux tray mouse and slide remote for the Google Daydream View controller.
Python 3.10+, BlueZ, Qt 6 and Linux uinput. No phone, headset, account,
downloaded app executable, background service or network endpoint required.
Experimental. Tested with synthetic packets, mocked device output and a real
Daydream View controller on CachyOS.

## First run

Review the three application modules before granting input access.
Use the distribution Python. Pick one install command.

**CachyOS / Arch**

```sh
sudo pacman -S --needed bluez bluez-utils python-bleak python-evdev python-pyqt6 acl
```

**Ubuntu 24.04+** (enable Universe if needed)

```sh
sudo apt install bluez python3-bleak python3-evdev python3-pyqt6 acl
```

If Bluetooth is disabled, run `sudo systemctl enable --now bluetooth`.
From the extracted daypointer directory, run as your desktop user:

```sh
/usr/bin/python3 -B daypointer.py --inspect
```

1. Click **Bluetooth settings** (KDE, GNOME or Blueman). Hold the round Home
   button to wake the remote and pair in the OS. Disconnect other hosts.
   Keep the bond. No pairing or trust changes are scripted.
2. Click **Paired devices**. Select the address of your own controller.
   If your alias doesn't contain Daydream, paste the address from
   `bluetoothctl devices Paired`. Verify it before starting.
3. Press Home to wake, release all buttons, click **Inspect**. Hold still
   until Ready. Check the five bits from left to right with individual presses:
   volume up, volume down, dash, circle, pad. Inspect simulates actions in the
   window only. It also saves settings, including the active profile.
4. Quit. For a first live test use the temporary permission below. Start
   without --inspect and click **Start** (while running the button
   reads **Stop**; it ends output and retries). Test on a blank desktop,
   then focus a disposable slideshow. Settings take effect immediately;
   only address changes need a restart.
   Each launch with a saved address starts automatically and stays in the tray;
   --no-start waits for an explicit start, --open shows the settings window.

## Input privilege

Inspect uses your ordinary BlueZ session and never opens uinput. For live use,
first check whether you already have write access with `test -w /dev/uinput`.
If needed, these commands grant your UID access to just the virtual input node.
Run them in a **Bash** terminal. Skip setfacl if you already have access.

```bash
sudo modprobe uinput
getfacl /dev/uinput
sudo setfacl -m "u:$(id -un):rw" /dev/uinput
/usr/bin/python3 -B daypointer.py
```

After **Quit**, remove the ACL entry you added (skip if it was already there):

```bash
sudo setfacl -x "u:$(id -un)" /dev/uinput
```

The grant lasts until removed or the node is recreated. Any process under
that UID can inject input during this time. Revocation does not close existing
handles. Never run the GUI with sudo. Avoid world-writable device permissions
and broad input group membership. Stop before locking or switching seats.
Startup prints actionable hints on stderr (module load, ACL grant and revoke,
Bluetooth power, pairing, OS-held connection). --diagnose runs the same checks
headlessly and exits.
The app declares only mouse axes, three buttons and the listed keys. This
limits accidental output through those devices, not what other programs with
node access could create. BLE address selection is not cryptographic identity.

**Optional persistent setup for a personal system with systemd-logind.**
After removing the temporary ACL, put the following single line in a new
`/etc/udev/rules.d/70-daypointer.rules` as root. Do not overwrite another rule.

```udev
SUBSYSTEM=="misc", KERNEL=="uinput", TAG+="uaccess"
```

If uinput does not load on boot, add a file
`/etc/modules-load.d/daypointer.conf` containing just `uinput`.
Reboot and check `getfacl /dev/uinput`. This extends access to active local
seat users, including other people who log in. Prefer temporary access on
shared hosts. To undo, remove only the files you added and reboot.

## Controls

| Input | Default |
| --- | --- |
| Home tap | Cycle profiles (mouse → presenter → …) |
| Hold Home 0.75 s | Freeze and relearn gyro bias. Hold still until Ready |
| App (dash) | Clutch: with Clutch gyro on, hold to point; with it off, hold to freeze |
| Pad press | Left button, including hold and drag |
| Upside (virtual) | Not a GPIO and not individually bindable: held while accel Y < −0.5 g, i.e. the device is clearly upside down. Include it in combos |
| Pad swipe | Fine movement; live unless gated by Clutch gyro / Clutch pad swipe |
| Volume + / − | Previous / next slide (KEY_PAGEUP / KEY_PAGEDOWN) |

The tray icon letter shows the current profile's first letter; its color shows
state: gray idle, amber searching, red while the OS holds the controller, blue
calibrating, teal/purple connected. The settings window uses the same icon.
Battery level (BLE 0x2A19) shows in the tooltip; at 20% or below the icon
gets a red battery badge. Status and readings labels reserve two lines so
neither wrapping nor longer messages shift the layout.

The seeded **mouse** profile moves with the gyro and freezes while App is
held; the seeded **presenter** profile does the reverse (Clutch gyro on).
Clicks and slide controls stay live in both.
**Clutch upright** (per profile) counts upside-down as a held clutch, a
second one next to the binding: mouse mode freezes the gyro while upside
down, presenter mode moves; Upside combos are unaffected.
Movement is relative like a mouse. There is no absolute screen orientation,
laser overlay or cursor warp. The presenter application must show the cursor.
Select another yaw axis if sideways rotation does little while rolling moves
the pointer. Reverse X or Y as needed. Speed is before desktop acceleration.

Each physical control can take any listed action: internal ones (Off = no
action, Clutch, cycle/reset, toggle config, mouse clicks) and `KEY_*`
symbols naming what the kernel actually receives, with the intent in
brackets where it helps (slide show, blank screen, volume). Keyboard actions
fire once per press, mouse actions support holding. Cycle profiles / reset
combines a short and a long press. Toggle config shows or hides the
settings window, like a tray click. Try mapping Volume + to right click for
desktop use. Pad swipe moves with Clutch gyro without holding App; check
**Clutch pad swipe** to gate it by the clutch again.

**Combos** are `<profile>/<mask>=<action>` keys. The **Combos (n)** group
lists the union of every profile's masks (mask plus member names, action
combo, − delete) while the action is the active profile's own (missing =
Off): switching tabs swaps the actions in place, never the rows. The mask
is the button string from the readings, MSB-first (Upside…Pad):
`010001=Right click` fires Right click while Volume + and Pad are held —
state-based, no timeout; **Add combo** there
(needs a connection) records every button bit pressed during a two-second
recording that starts with the first button press (virtual Upside counts;
the detected names are shown live), locks when the clock expires, shows the
locked names and stores the row with action Off once the keys are released
— no OK click; Cancel aborts. Masks already defined, and single buttons except
the virtual Upside, are rejected with a hint. Among overlapping combos the most specific
(largest popcount, ties in config order) wins alone and suppresses the
individual bindings of the buttons its mask covers; a member pressed early,
before any combo matches, still fires its individual binding first.
The tab row and the tray's **Next profile** action switch profiles even if
Home is remapped. A tray click toggles the settings window; Close hides it when a tray is available. GNOME may
require AppIndicator support. Without a tray leave the window minimized.
Quit exits completely.

## Profiles

Each profile owns its five button bindings and its **Clutch gyro**,
**Clutch pad swipe** and **Clutch upright** toggles; speed, dead zone,
calibration tolerance, yaw axis, reverse axes, address and bias stay global.
Profile-owned controls live in the **Profiles** group (tab row, bindings,
Clutch gyro, Clutch pad swipe, Clutch upright, Reset bindings); all other
settings are in **General**. A fresh install seeds *Mouse* (Clutch
gyro off) and *Presenter* (on). The tab row switches profiles — click, or
wheel over the tabs; right-click a tab to **Rename** or **Delete** it and the
**+** button adds a `Profile N` immediately. Names are trimmed, limited to 16
characters and must be unique; the last profile cannot be deleted. Switching
applies the new bindings and gating to a running engine immediately. The ini
records the order in `profile_order` and the active name in `profile`, and
carries `config_version`: an ini without the current version is refused and
reseeded.

## Troubleshooting

- If searching loops, wake the controller during a scan. If already connected
  to the desktop, disconnect in the OS without forgetting it and wake again.
  Bleak scans by address, then by the advertised name. Confirm the bond if connected without notifications.
  Stop and restart after Bluetooth adapter changes.
- Calibration accepts 40 consecutive quiet samples. A soft surface helps.
  Raise Calibration tol (°/s) to accept hand tremor. The learned bias persists
  in settings and reloads at the next start; Recalibrate or holding Home
  replaces it. Increase the dead zone for jitter. Very slow deliberate movement may be
  learned as bias. A gap over 350 ms releases held buttons. Reconnect starts
  disarmed until every button is up. Hold Home again if drift returns.
- If the cursor works but keys don't, verify window focus and check desktop
  input policies. No Xwayland injection is used. Physical behavior depends
  on the compositor and kernel. The tray shortcut opens system settings,
  not a particular pairing dialog on every desktop.
- Preferences are in Qt's DayPointer/DayPointer user settings (normally
  ~/.config/DayPointer/DayPointer.conf): global keys plus one section per
  profile, gated by `config_version`. Quit before deleting to reset.
  No autostart is installed. Run one instance at a time; a second instance
  warns on stderr and exits.

## Review and development

- engine.py implements the packet format, calibration, gating and bindings.
  See [Paprika protocol notes](https://github.com/nullstalgia/daydream-catcher/blob/main/Writeups/Reference%20-%20Daydream%20%28Paprika%29.md).
  The decoder reads timestamp, angular rates, touch and buttons from 20 bytes.
  No firmware writes. Sensor orientation fields are intentionally unused.
- devices.py subscribes via Bleak and emits evdev events. daypointer.py
  handles UI, saved preferences, timeout handling and fixed OS shortcuts.
  No controller or settings values are executed as shell commands.
- Run `python3 -m unittest -v` without dependencies. With the desktop
  dependencies run `python3 smoke.py` for an offscreen, device-free test.
  Headless Qt can warn about a missing tray. Neither test requires privileges.
- Optional environment isolation with distro packages:
  `/usr/bin/python3 -m venv --system-site-packages ../daypointer-env`
  then `../daypointer-env/bin/python daypointer.py --inspect`.
  Ubuntu may need python3-venv. A venv or pyenv selects dependencies and
  does not sandbox them. A separate pyenv interpreter needs compatible
  PyQt6, bleak and evdev installed for that interpreter.
- For a network-isolation check on hosts allowing unprivileged user
  namespaces, try `unshare --user --map-current-user --net /usr/bin/python3 daypointer.py --inspect`.
  Desktop sockets/BlueZ still need to work. Skip this if blocked by policy.
  This does not isolate system D-Bus or virtual input. Docker and bwrap would
  need explicit desktop, BlueZ and device access for live use. No privileged
  container or untested sandbox profile is required or provided.

## Origins

DayPointer started as an attempt to give an old Google Daydream
controller a second life as a Linux air mouse and presentation
remote.

The goal was to create a small, auditable, open-source alternative
that works with modern Linux desktops, including Wayland.

The initial implementation was generated with assistance from
OpenAI's ChatGPT (Astra 6.3) and subsequently modified, tested and
refined on real hardware by the project maintainer. All subsequent
work was done by Qwen4. No line of code was written by the
maintainer: DayPointer is 100% AI-generated, directed, reviewed
and hardware-tested by the maintainer.

## Acknowledgements

Special thanks to:

- [nullstalgia/daydream-catcher](https://github.com/nullstalgia/daydream-catcher)
  for the detailed reverse engineering and documentation of the
  Daydream controller's Bluetooth protocol.
- [mrdoob/daydream-controller.js](https://github.com/mrdoob/daydream-controller.js)
  for pioneering work on accessing the Daydream controller
  through Bluetooth LE.
- [kaminoer/Dream-Mouse](https://github.com/kaminoer/Dream-Mouse)
  for demonstrating the potential of repurposing VR controllers
  as everyday input devices.

DayPointer is built using Python, Bleak, python-evdev and PyQt6.

## Disclaimer

DayPointer is an independent community project and is not
affiliated with or endorsed by Google.

## License

Copyright (c) 2026 Arne Zellentin

DayPointer is distributed under the GNU General Public License
version 3 or later. See [LICENSE](LICENSE) for details.
