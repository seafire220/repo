# One-off steps

Each `*.sh` file here is a one-off step: a short shell script that every ordinary update carries, and that
runs once on each device that has not run it yet (docs/32-updates.md, "One-off steps"). Use one for a change
an update's files cannot make by themselves on devices already sold: a line in the boot settings, a system
setting outside the software, a file in the wrong place on old cards. New cards never run them: an image
records every step there is as done when it is built.

- Name: an order and a few words, letters, digits, dots, dashes and underscores, ending `.sh`
  (`0001-quiet-boot-on-old-cards.sh`). Steps run in name order. Never rename or reuse one: a device knows a
  step by its name.
- It runs as root with `/bin/sh -e`, while the system partition and the boot partition are writable, before
  the new version starts, with these set:
  - `COMPANION_KIND`: `pi` or `tvbox` (a step for one kind does nothing on the other);
  - `COMPANION_BOOT`: where the boot partition is (`/boot/firmware` on a Pi, `/boot` on a TV box);
  - `COMPANION_RELEASE`: the new version's folder, with its files (`$COMPANION_RELEASE/system/...`);
  - `COMPANION_DATA`, `COMPANION_APP`, `COMPANION_ROOT` (`/`), `COMPANION_VERSION` (the version before).
- **It runs before the new version's system files are put in place.** A step that needs one of them puts it
  in place itself from `$COMPANION_RELEASE/system/` (a box's own files: `system/tvbox/`). Services new in a
  version need no step: updates switch them on (`SWITCHED_ON` in the updater), and take away the files a version
  no longer has. An example step is in `ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md`, "One-off steps".
- Make it safe to run twice (it can be cut short by a power cut, and runs again): check before changing.
- If it fails (exits other than 0), the update stops and the device puts its system back as it was before
  the update (a copy is kept first), then reports what the step said.

An update carrying a step the device has not run keeps a copy of the system first and restarts to try the
change, as an update carrying operating-system packages does; the device goes back to the copy if the
changed system does not start.
