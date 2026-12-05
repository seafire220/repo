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

## How the device keeps its system files

Each version carries its own list of its system files (`system/files.json`). **You never write or edit that
list:** the update build makes it from the updater's table (`SYSTEM_FILES`, `TVBOX_FILES` and `SWITCHED_ON` in
`device/updater/companion-update.py`), so keeping the tables right (below) is all there is to do. Whenever the
device moves to another version (an update, going back, or a failed update undone), it makes its system files
match that version:
- it puts that version's files in place;
- it takes away the files the outgoing version had and this one does not, stopping and switching off a
  service first;
- it switches on services that are new in this version.

Going back does the same in reverse, so nothing piles up from update to update. A service both versions have
is left as it is (a TV box keeps its USB services off). The updater only touches the places system files go,
never stops its own services, and takes nothing away if a version's list looks wrong (a file it would not put
in place, or the updater's own services left out).

## The places to change

| | For both kinds | For TV boxes only |
|---|---|---|
| 1. Put the file in | `device/` (`systemd/` for a service, `config/` for a setting) | `tvbox/` (`bin/` for a program, `config/` for a service or setting) |
| 2. The build's list, in `device/release.py` | `SYSTEM_FILES` | `TVBOX_FILES` |
| 3. Where it goes on the device, in `device/updater/companion-update.py` | `SYSTEM_FILES` | `TVBOX_FILES` (with its permissions) |
| 4. New cards: the card installer | `device/install.sh`, in both places (below) | `tvbox/install.sh`, in both places (below) |
| 5. A **new service** that should run | `systemctl enable` in `device/install.sh`, and add it to `SWITCHED_ON["pi"]` (and `["tvbox"]`) in `device/updater/companion-update.py` | `systemctl enable` in `tvbox/install.sh`, and add it to `SWITCHED_ON["tvbox"]` in `device/updater/companion-update.py` |

For step 5, updates then switch the service on for devices already sold. No one-off step is needed.

**"Both places" in the installer** means:
- the file's own place on the system;
- **and** the card's first version folder: `"$STAGING/system/"` in `device/install.sh`, `"$RELEASE/system/tvbox/"`
  in `tvbox/install.sh`. Then going back to that version puts the file back.

Copy what the lines around it do.

### What a system file can be, and where it can go

- **Any kind of file:** a service, a script or program, a rule, a settings file. There is no special format.
- **Its permissions:** one of three: `0o644` (an ordinary file), `0o755` (a program or script), `0o600` (readable
  by the system only, as a saved network connection must be).
- **Where it goes:** one of these folders (`SYSTEM_PLACES` in `device/updater/companion-update.py`):
  - our own: `/usr/local/lib/companion/`, `/usr/local/lib/companion-tvbox/`;
  - the system's, for settings each one adds to: `/etc/systemd/system/` (services, and changes to them in
    `NAME.service.d/`), `/etc/systemd/system.conf.d/`, `/etc/systemd/journald.conf.d/`, `/etc/systemd/logind.conf.d/`,
    `/etc/udev/rules.d/`, `/etc/udev/hwdb.d/` (key maps), `/etc/polkit-1/rules.d/`,
    `/usr/lib/NetworkManager/system-connections/`, `/etc/NetworkManager/conf.d/`, `/etc/modprobe.d/` (kernel module
    options), `/etc/sysctl.d/`, `/etc/tmpfiles.d/`, `/etc/alsa/conf.d/` (sound).
- **In the system's folders, our file has "companion" in its name** (or its folder's: `companion-stage.service.d/`),
  so a list can never name one of the operating system's own files. In our own folders any name will do.
- **Somewhere else?** Add the folder to `SHARED_PLACES` (or `OWN_PLACES`, for a folder only we use) in
  `device/updater/companion-update.py`, and say why in its comment. A device takes a new folder from the update after
  the one that brings it (the updater that installs an update is the one already on the device), so add folders
  before devices are sold where you can. A file that must change something the system already has (a line in
  `config.txt`, the device's own settings file) is not a system file: that is a one-off step (below).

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
- **Removing:** take it off the lists and out of the card installer. The update takes it away from devices
  already sold (a service is stopped and switched off first), and going back to the version before puts it
  back.
- **A renamed service** is one service removed and another added: the update stops the old one and switches
  the new one on (if it is in `SWITCHED_ON`).

## The touch edition

Touch and non-touch are not different software. The touch edition is one line in the device's settings file,
`COMPANION_TOUCH=on`, written when a touch card image is made.
- Both editions take the same updates, from the same update repository.
- Updates never change the settings file, so a touch device stays one.
- **The maker sets touch per card** by the image written to it: the `-touch` image or the other (or the
  **touch** box when building an image on GitHub). Nothing is set in an update.
- **The device's owner (the buyer) can change it later** with **Touch on** on the settings page (every device
  has it). Their choice is kept with the device's data and wins over the card's line either way, so a device
  whose line is wrong is put right there. **Reset** on the settings page (it removes everything the owner added)
  takes the device back to how its card was made.
- Something only for touch screens checks whether touch is on (`Touch.on()` in the core), as the on-screen
  controls do. There is no touch list, folder or repository.

The editions differ only as card images: each version has two image files, one of them `-touch`.

## One-off steps

Use a one-off step for what files alone can't do on devices already sold:
- change a setting that was made once, when the card was made (the device's settings file, a box's screen
  settings, the Pi's boot settings);
- put right something on cards made before a change.

How they work:
- A step is a short script in `device/steps/`, named with an order and a few words
  (`0001-example-setting-on-older-boxes.sh`).
- Every update carries it, and each device runs it once, as root, before the new version starts.
- The full rules are in `device/steps/README.md`.

For example, adding a new setting to the settings file of boxes made before it existed:

```sh
#!/bin/sh
# Boxes made before COMPANION_EXAMPLE existed get it in their settings file (new cards: tvbox/install.sh adds it).
[ "$COMPANION_KIND" = tvbox ] || exit 0
settings="$COMPANION_ROOT/etc/default/companion"
grep -q '^COMPANION_EXAMPLE=' "$settings" || printf 'COMPANION_EXAMPLE=on\n' >> "$settings"
```

- `COMPANION_KIND` is `pi` or `tvbox`, so a step meant for one kind does nothing on the other.
- It checks before changing, so running it twice (after a power cut, say) does no harm.
- **Steps run before the new version's system files are put in place.** A step that needs one of those files
  must put it in place itself, from `$COMPANION_RELEASE/system/` (the box's own files are in `system/tvbox/`).

## Check it

1. **Run the tests.** Either run
   `cd core && python3 -m unittest tests.test_device_files tests.test_updates tests.test_tvbox`,
   or push to a branch and look at its **Tests** on GitHub. They fail, and say what to add, when:
   - a file in `device/` or `tvbox/` is on no list;
   - the build's list and the updater's list disagree;
   - a card installer leaves out a file that updates carry;
   - `SWITCHED_ON` and the services the card installers switch on disagree.
2. **Try it on your own device.** In the release desk, choose the branch under **Build from**, then press
   **Show the file**. On the device's settings page, go to Device → Software → choose an update file. More in
   `docs/32-updates.md`, "Working on a branch".

## What catches a mistake, and what you'll see

A mistake with system files is caught at four points. Each one says what is wrong and names this page.

| Where | When | What it catches | What happens |
|---|---|---|---|
| **Tests** on GitHub | every push, on any branch | a file in `device/` or `tvbox/` on no list; the build's list and the updater's disagree; a card installer leaves a file out; `SWITCHED_ON` and the installers disagree | the branch's Tests fail, saying what to add |
| **The update build** (*Make an update*, or `release.py build`) | before anything is built | the build's list and the updater's disagree; a listed file is missing from the project; the version's list would not be trusted by devices | no update is built |
| **Signing and publishing** (the release desk, or `release.py sign`) | before an update is signed | the update's list of system files would not be trusted by devices: a file going where system files never go, or with an odd mode; a listed file it does not carry; the updater's own services left out | nothing is signed or published |
| **The device** | while it installs a version | a version's list it does not trust (all the above, should one get this far) | it still puts that version's files in place, but takes nothing away and switches nothing on, and its log (`journalctl -u companion-update`) names this page |

The card-image check (`check-image.sh`, run by every card-image build) also checks that a new card's first
version carries its list.

## What can't go wrong

An update can't reach the wrong kind of device, whatever files it holds:
- Each update carries, inside it, which kind of device it is for and where those devices look for updates.
- The release desk publishes it there.
- Each device checks again before installing it.

The worst a mistake here can do is fail the tests or stop a build.
