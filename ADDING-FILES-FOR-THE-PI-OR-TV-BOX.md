# Adding files for the Pi or the TV box

**Read this before you add, move, rename or remove any file in `device/` or `tvbox/`.** If something here is
missed, the **Tests** check on GitHub fails, says what to add, and points to this page.

## Do you need this at all?

Usually not. Everything in `core/` (the main program, its settings page, characters, voices) and `stage/` (the
screen program) is **shared by both kinds of device**, and updates carry those folders whole. Change or add
files there and both kinds get them with their next update. There is nothing else to do.

If something should behave differently on a TV box, make it a **setting** the shared program reads, not a
separate file (see "Different on each kind", below).

This page is for **system files**: a service, a helper program, or a system setting, in `device/` or `tvbox/`.

## Why it matters

- A device that is already sold gets new files **only through updates**.
- An update carries **only the system files its build lists**. Each kind of device has its own list.
- The card installer only reaches **new cards**.

So a system file that is put on new cards, but is not on the build's list, never reaches the devices already
sold.

## The places to change

| | For both kinds | For TV boxes only |
|---|---|---|
| 1. Put the file in | `device/` (`systemd/` for a service, `config/` for a setting) | `tvbox/` (`bin/` for a program, `config/` for a service or setting) |
| 2. The build's list, in `device/release.py` | `SYSTEM_FILES` | `TVBOX_FILES` |
| 3. Where it goes on the device, in `device/updater/companion-update.py` | `SYSTEM_FILES` | `TVBOX_FILES` (with its permissions) |
| 4. New cards: the card installer | `device/install.sh`, in both places (below) | `tvbox/install.sh`, in both places (below) |
| 5. A **new service** must also be switched on | `systemctl enable` in `device/install.sh`, and a one-off step for devices already sold | `systemctl enable` in `tvbox/install.sh`, and a one-off step for boxes already sold |

**"Both places" in the installer** means:
- the file's own place on the system;
- **and** the card's first version folder: `"$STAGING/system/"` in `device/install.sh`, `"$RELEASE/system/tvbox/"`
  in `tvbox/install.sh`. Then going back to that version puts the file back.

Copy what the lines around it do.

### Example: a new helper program for TV boxes

1. Add the program as `tvbox/bin/companion-tvbox-example`, and make it executable (`chmod +x`).
2. In `device/release.py`, add to `TVBOX_FILES`:
   `"companion-tvbox-example": "tvbox/bin/companion-tvbox-example",`
3. In `device/updater/companion-update.py`, add to `TVBOX_FILES`:
   `"companion-tvbox-example": ("usr/local/lib/companion-tvbox/companion-tvbox-example", 0o755),`
   - `0o755` is for a program; use `0o644` for a service or a setting.
   - The first part is its place on the device, without the first `/`.
4. In `tvbox/install.sh`, add it to two lines:
   - the line that installs the box's programs into `"$LIB/"`;
   - the line that copies them into `"$RELEASE/system/tvbox/"`.

## Only for the Pi

There is no Pi-only list yet. A Pi-only file goes with **both** kinds, and must do nothing on a TV box. Two
existing examples:
- the Pi's screen-brightness rule finds no Pi screen on a box;
- a box's settings switch the USB connection to a computer off.

Follow "For both kinds", and make sure the file is harmless on a box. If one ever must not be on a box at all,
the build needs a Pi-only list like `TVBOX_FILES`: ask Claude to add one.

## Different on each kind

Choose the first of these that works:

1. **A setting.** One shared program or file reads a value from the device's settings file
   (`/etc/default/companion`; a box's values are in `tvbox/config/companion-tvbox.default`).
   - Updates never change that settings file.
   - So a **new** setting must work on devices already sold without it. Either give it a default in the program
     that suits both kinds, or add the line with a one-off step.
2. **A TV box override** of the shared file. For example, `tvbox/config/companion-stage-tvbox.conf` changes how a
   box starts the screen program. The override is a TV-box-only file (above).
3. **One file per kind, chosen by the build**, as the update address is (`device/config/update.json` and
   `tvbox/config/update.json`). This changes the build itself (`KINDS` in `device/release.py`): ask Claude.

## Settings made once, when a card is made

Some files must never be overwritten by updates, such as the device's own settings or a box's screen settings.
- Install them only in the card installer.
- Add them to `NOT_IN_UPDATES` in `core/tests/test_device_files.py`, with the reason.
- To change one on devices already sold, use a one-off step.

## Tools that never go on a device

These are scripts that build, check or release things. Add them to `NEVER_ON_A_DEVICE` in
`core/tests/test_device_files.py`, with what they are. Documents (`.md`) need nothing.

## Moving, renaming or removing a file

- **Moving or renaming:** change every place above that names it. If you miss one, the build stops with an
  error before anything is published.
- **Updates only add and replace files; they never delete them.**
  - A device that is already sold keeps the old file.
  - If it was a service, it keeps running beside the new one.
  - Take the old one away with a one-off step: `systemctl disable` it, then delete the file.

## One-off steps

Use a one-off step for what files alone can't do on devices already sold:
- switch on a new service;
- change a setting that was made once, when the card was made;
- take an old file away.

How they work:
- A step is a short script in `device/steps/`, named with an order and a few words
  (`0001-switch-on-the-example-service.sh`).
- Every update carries it, and each device runs it once, as root, before the new version starts.
- The full rules are in `device/steps/README.md`.

**Steps run before the new version's system files are put in place.** A step that needs one of those files
must put it in place itself, from `$COMPANION_RELEASE/system/` (the box's own files are in `system/tvbox/`).

For example, switching on a new service on TV boxes:

```sh
#!/bin/sh
# Boxes made before the example service existed get it switched on (new cards: tvbox/install.sh does it).
[ "$COMPANION_KIND" = tvbox ] || exit 0
# Steps run before the new version's system files are put in place, so this one puts its file in place itself.
install -m 0644 "$COMPANION_RELEASE/system/tvbox/companion-tvbox-example.service" "$COMPANION_ROOT/etc/systemd/system/"
systemctl --root="$COMPANION_ROOT" enable companion-tvbox-example.service
```

`COMPANION_KIND` is `pi` or `tvbox`, so a step meant for one kind does nothing on the other.

## Check it

1. **Run the tests.** Either run
   `cd core && python3 -m unittest tests.test_device_files tests.test_updates tests.test_tvbox`,
   or push to a branch and look at its **Tests** on GitHub. They fail, and say what to add, when:
   - a file in `device/` or `tvbox/` is on no list;
   - the build's list and the updater's list disagree;
   - a card installer leaves out a file that updates carry.
2. **Try it on your own device.** In the release desk, choose the branch under **Build from**, then press
   **Show the file**. On the device's settings page, go to Device → Software → choose an update file. More in
   `docs/32-updates.md`, "Working on a branch".

## What can't go wrong

An update can't reach the wrong kind of device, whatever files it holds:
- Each update carries, inside it, which kind of device it is for and where those devices look for updates.
- The release desk publishes it there.
- Each device checks again before installing it.

The worst a mistake here can do is fail the tests or stop a build.
