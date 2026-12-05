# Software updates for sold devices

**In diagrams:** [updates-guide.html](updates-guide.html) (open it in a browser): the route an update travels, making one with the release desk, the three kinds, how a device chooses, a whole-system update, the ways by hand, setting up a laptop, and where everything lives.

Status: 2026-11-20. Built and tested in software (`core/tests/test_updates.py`): signing, checking,
downloading, the settings page, and the installer itself switching versions and going back. Not yet
tried on a real Pi. 2026-11-29: operating-system packages, one-off steps and whole-system updates
(`core/tests/test_system_updates.py`, and the start-up part inside the real Raspberry Pi OS and Armbian
start-up systems: "Whole-system updates", below). 2026-11-30: a whole TV box system at full size (2 GB, 58,419
files) put in by the box's real start-up system under emulation, in 11 minutes (the copy of the old system
10 of them, putting the new one in 34 seconds): every file as the image has it (kind, permissions, owner, size,
links), the device's data, name and settings kept, a program's capability kept; three starts without an
answer then put the old system back, in under a minute.

A device you have sold keeps getting your fixes. It looks for updates twice a day and installs them at
night. Updates must be **signed with your key**: a device installs nothing else. If a new version does
not start properly, the device goes back to the one before **by itself**. Characters, memories, keys,
settings and Wi-Fi are never touched.

An update can reach three depths, and each comes with its own way back:

| Kind | Changes | Way back if it does not start |
|---|---|---|
| **Ordinary update** (most) | The device's own software: the core, the settings page, the stage, models, the device's own services | The version before, kept beside it (a minute) |
| **Ordinary update with operating-system packages or one-off steps** | Also packages of the operating system (security fixes, a new library, the kernel) and small changes anywhere on the system | A copy of the whole system partition, made first; put back at the next start (a few minutes) |
| **Whole-system update** (for a problem nothing else reaches) | The whole system partition, replaced by one from a new image | The same: a copy of the old system, put back at the next start |

## How it works

```
Your computer                         Your update address (any HTTPS host)          Each device
device/release.py build  ──upload──▶  latest.json                    ◀──twice a day── checks
  signs with your private key         companion-2026.12.1.update     ──download──▶    checks the signature
                                                                                      installs at night
```

**The update file** is `companion-<version>.update`. It holds three things:
- the new software (`payload.tar.gz`): the core service, the settings page, the stage program, built-in animations, system files, the updater, and optionally Python packages and models;
- a manifest naming its version and the payload's SHA-256;
- your Ed25519 signature of the manifest.

A valid signature therefore vouches for every byte.

**On the device**, two parts do the work, kept apart on purpose:

| Part | Runs as | Does |
|---|---|---|
| The device's service (`core/companion/updates.py`) | Its own unprivileged user, as now | Looks for updates; downloads and checks them; shows them on the settings page; asks for one to be installed by writing a request file. It cannot change the software |
| The installer (`device/updater/companion-update.py`) | Root, started by systemd when a request appears (`companion-update.path`) | Checks the signature again itself, trusting nothing it was told; puts the new version beside the running one; switches to it; restarts; waits for it to answer; goes back if it does not |

Each version lives in its own folder, `/opt/companion/releases/<version>`:
- `current` points at the running version and `previous` at the one before;
- `core`, `bin` and `share` point into `current`.

Installing switches `current` in one step. Going back switches it again. A version carries its own system files (services, permissions) and its own list of them (`system/files.json`), and the device's system files are always the running version's: switching to a version puts its files in place, takes away those the outgoing version had and it does not (a service stopped and switched off first), and switches on services new in it. Going back does the reverse, so nothing piles up from update to update (ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md, "How the device keeps its system files").

**"Starts properly"** means both of these:
- within two and a half minutes, the service answers `/api/health` with the new version;
- the screen program then stays up, without restarting more than once in 20 seconds.

Otherwise the installer switches back. The settings page then says what happened, for example: "Version 2026.12.1 did not start properly, so the device went back to 2026.11.20."

**If the power goes off during an update**, the next start finishes the job (`companion-update-boot.service`):
- If the switch had happened, the new version gets its health check, and is undone if it fails.
- If it hadn't, the old version simply carries on, and the page says the update was cut short.

The updater itself uses only Python's own library and the `openssl` program, so an update that breaks the device's Python packages can't break the updater.

**On a read-only system** (images built with power-cut protection, `33-finishing.md`), the installer
makes the system partition writable when it starts, and read-only again when it is done. A power cut in
between is handled as above. The device's data, on its own partition, is never touched.

## What the buyer sees

On the settings page, **Device → Software**:
- the version installed, and whether it is up to date;
- **Check for updates**, and **Install the update** with its notes;
- **Go back to the previous version**;
- two switches, both on by default:
  - *Look for updates automatically* (twice a day, at a random minute, so devices don't all ask at once);
  - *Install them at night* (between 2 and 5 am, and only if nobody has talked to the character for half an hour).
- **Without internet**, the buyer can choose an update file you send them. It is checked exactly like a downloaded one.

While installing, the screen says "Updating". The character comes back in a minute or two.

## Set up (done, 2026-11-20)

| | |
|---|---|
| **Your key pair** | Made with `release.py keygen`. The public half is `device/config/update-key.pem`, fingerprint **3D92 866F 8686 CCB3**. The private half is on your computer, normally `~/companion-signing/update-key-private.pem` |
| **The update address** | [seafire220/update-repo](https://github.com/seafire220/update-repo), a public repository just for updates. `device/config/update.json` points devices at `https://github.com/seafire220/update-repo/releases/latest/download/latest.json`, which always serves the newest release's files. Until the first release it answers "not found", which devices take as "up to date" |

Build the device images you sell from now on. `device/check-image.sh` fails an image that has no update key.
A device made before this can only be updated by re-flashing its card.

### Your keys

The two `.pem` files are **plain text**. Nothing opens them, and nothing needs to:
- Double-clicking one on a Mac starts Keychain Access, which can't use this kind of key. That's expected and harmless. Keychain and passkeys play no part here.
- To look at the public key, open it in TextEdit. Never paste the private key anywhere: not in a chat, an email, GitHub or a cloud note.
- The release tool reads the private key by its place on disk. Leave it in `~/companion-signing` (in Finder: **Go → Home → companion-signing**), and the tool finds it by itself.

**Back the private key up** somewhere safe and offline-ish: an encrypted USB stick, or a password manager that stores files (1Password, Bitwarden). Lose it, and you can never update the devices you have sold. Whoever has it can update all of them.

**Check it**, in Terminal, in the project folder:

```bash
python3 device/release.py check
```

It prints both keys' fingerprints and says whether they match; it should say `3D92 866F 8686 CCB3` twice.
Nothing here needs OpenSSL: the tool signs in plain Python (`device/ed25519.py`), with exactly the bytes OpenSSL makes (tested). That matters on a Mac, whose `openssl` may not do this kind of key.

## Releasing an update

Every update goes the same way, whatever it changes. The update repositories are where devices look: each
kind of device only ever looks in its own, and refuses the other kind's updates even if they reach it.

```
1. The change          2. Build it (GitHub)              3. Publish it (your laptop)          4. The devices
code in this      ──▶  Actions → Make an update     ──▶  python3 device/release.py      ──▶  find it within half a day,
repository, pushed     (or Make a TV box update)        publish <the run's link>             install it at night (or at once,
to main                → unsigned update, ~15 min       downloads, checks, signs, releases   from their settings page)
```

### The release desk (the easy way)

Steps 2 and 3 from one page in your browser, on your own computer. Double-click **Release desk** on your Desktop
(made by the setup below; or, in the project folder, `device/release-desk/start-mac.command`, on Windows
`start.bat`, on Linux `start.sh`). A small window shows what it is doing (leave it open), and the desk opens in
your browser:

- **On the devices now:** what each kind of device is offered, and the drafts waiting, each with **Publish to
  the devices** and **Delete**.
- **Make an update:** tick the devices it is for, check the version (it suggests today's date, or the next one
  free), say what changed, choose what happens **when it is built**, and **Build the update**:
  - **Make a draft to try first** (the usual): once GitHub has built it, the desk signs it and makes a draft
    release in the right update repository by itself. Try it on your own device, then **Publish to the devices**
    on its card.
  - **Publish it to the devices**: the same, straight to the devices.
  - **Wait for me**: it waits under Builds for you to press **Publish…**.

  The desk does this while it is open (signing needs your computer); if you close it, it carries on when you
  open it again. **What is in the update:** GitHub builds it from the project as it is on GitHub when you press
  Build (its `main` branch, with everything pushed to it), so there is nothing to upload; the update is the whole
  software at that moment, so a device that missed earlier updates still gets everything. The signing step shows
  which commit it was built from. Operating-system packages are an option inside, with the card image the devices were made from
  chosen for you.
- **Builds:** each GitHub build, step by step. **Publish…** on a built one asks only **Publish to the devices** or
  **Make a draft to try first**, then shows it being downloaded, checked, signed and released. **Show the file**
  finds the signed update, to choose on your own device's settings page.
- **Build from:** `main` (what devices get), or a branch for a test build ("Working on a branch", below): a draft,
  marked as a test build, for your own device only.
- **Whole-system update** and **By hand** (an update file you already have, released the same way), folded away
  until needed.

Nothing is ever added to the update repositories' files: each update is a *release* of its update repository
(its Releases section), holding two files, the signed update and `latest.json`, which is what devices read.

**How it knows which repository.** Not from folders or file names: each update carries, inside it, the kind of
device it is for and the address where those devices look for updates, put there by its build (Make an update,
or Make a TV box update). The desk opens the update, checks the two agree (and refuses to sign it if not), and
publishes it in the repository at that address, the one its devices read. Devices check again: each installs
only updates signed by your key and made for its own kind.

It signs with your key, which never leaves your computer, and answers only the browser it opened. It says if
`gh` is missing or not signed in, if the key is not the project's, and if this copy of the project is behind
GitHub (**Get the latest** brings it up to date). It refuses a version devices would not take (one not newer
than what they have, or than the newest card image of their kind, which devices are made from), and never
releases one older than what they have. Close it with **Close the desk** (or by closing its window).

**The first time on a laptop** (a Mac): open Terminal (Applications, Utilities, Terminal), paste this line, and
press Return:

```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/seafire220/repo/main/device/release-desk/setup-mac.sh)"
```

It puts a copy of the project in your home folder (`~/companion-project`), installs what the desk needs if it
is missing (Apple's developer tools, which bring git and Python 3; GitHub's `gh`, through Homebrew if you have it,
otherwise from GitHub, with no password needed), signs `gh` in to GitHub (in your browser), finds your signing
key (`~/companion-signing/update-key-private.pem`; if it is elsewhere on the Mac it offers to copy it there), and
puts **Release desk** on your Desktop. Run it again any time to bring everything up to date. On Windows or Linux:
`git clone https://github.com/seafire220/repo.git`, install `gh` and sign in (`gh auth login`), then open
`device/release-desk/start.bat` (or `start.sh`).

### In Terminal (the same, by hand)

1. **The change.** The fix or improvement goes into this repository and is pushed to `main` (when Claude
   works on it, Claude does this and runs the tests).
2. **Build it.** On GitHub: **Actions → Make an update** (Raspberry Pi devices) or **Make a TV box update**
   (TV boxes) **→ Run workflow**. Give the version, newer than the last (dates work well: `2026.12.1`; a
   second one that day is `2026.12.1.2`), and what changed, as buyers will read it. The other two boxes stay
   empty unless the change needs operating-system packages (below). The workflow runs every test, builds the
   screen program, and makes `companion-2026.12.1.unsigned.update`. About fifteen minutes. Claude can start
   this for you and give you the run's link. A change for both kinds is built twice, once by each workflow.
3. **Publish it**, in Terminal, in the project folder on your laptop, with the run's link:

   ```bash
   python3 device/release.py publish https://github.com/seafire220/repo/actions/runs/123456789
   ```

   It downloads the update the run made, checks it (it carries your key and its update address, so devices
   can go on updating), signs it with your key, says what it is about to do, and on your **y** creates the
   release `v2026.12.1` in the right update repository: [seafire220/update-repo](https://github.com/seafire220/update-repo)
   for a Pi update, [seafire220/update-repo-tv](https://github.com/seafire220/update-repo-tv) for a TV box update.
   Nothing to type about where it goes: the update knows its kind. The signed files are kept in
   `dist/published/`.
   - **To try it first:** add `--draft`. Devices never see a draft. Choose the signed file on your own
     device's settings page (**Device → Software → choose an update file**), then publish the draft with
     the `gh release edit ... --draft=false --latest` line it prints (or the draft's **Edit → Publish
     release** on GitHub).
   - **Once on each laptop:** it uses GitHub's command-line tool. On a Mac: `brew install gh`, then
     `gh auth login` and follow its questions (GitHub.com, HTTPS, log in with a browser).
4. **The devices** look twice a day, at a random minute, and install it at night (2 to 5 am) when nobody is
   talking to the character. To have one install it now: its settings page, **Device → Software → Check for
   updates → Install the update**.

**By hand**, without `publish`: download the run's artifact, sign it with `python3 device/release.py sign
FILE.unsigned.update`, and make a release in the update repository with the two files it writes (tag
`v<version>`). The result is the same.

Building on your own computer instead of GitHub also works, if it has a cross-compiler for the Pi
(`stage/README.md`):

```bash
python3 device/release.py build --version 2026.12.1 --stage-binary stage/target/aarch64-unknown-linux-gnu/release/stage --notes "Kinder greetings"
```

It refuses to sign with a key that doesn't match `device/config/update-key.pem`, because devices would refuse that update.

**Python packages and models.** If a version needs a new Python package, add `--requirements FILE --wheels DIR`. The wheels must be built for 64-bit ARM, and they install from the update itself, never from the internet. To ship a new model, use `--models DIR`.

## Working on a branch

Changes can be made on a branch of the project (not `main`) and merged into `main` once they are right. Devices
only ever get what is built from `main`, so nothing on a branch can reach them.

- **Tests run on every branch.** Every push to any branch runs **Tests** on GitHub (the core service with the
  updaters and the release tools, the screen program, its licence list, and that every script parses), and the
  "try it on a computer" and Character Studio checks when their files change. A branch's page on GitHub (or its
  pull request) shows a tick or a cross for each.
- **A test build, for your own device.** In the release desk, **Build from** the branch. Once built, it becomes a
  draft in the right update repository, titled "… (test build from *branch*)". Try it on your own device (**Show
  the file**, then the device's settings page, Device → Software → choose an update file). The desk never publishes
  a test build to devices: it offers no button for it, and refuses if asked. Delete it when done.
- **Then merge it into `main`** (Claude does, when you say so, or you press **Merge** on its pull request on
  GitHub), and build from `main` as usual.

**Merges while a card image builds.** A card-image build makes its draft release in its first minute, while
`main` is still the commit it builds, and only adds its files to it at the end (`device/release-draft.sh`). So a
merge while it builds, even one that changes the build workflows, cannot stop its release. (Made at the end, as
before 2026-12-05, GitHub refused it: "Resource not accessible by integration".) Only a build told to publish at
once may then be refused that last step; its draft has everything, so publish it on GitHub (the release's Edit
page). A build that fails takes away the empty draft it made.

## Operating-system packages and one-off steps

An ordinary update can also carry **operating-system packages** (security fixes, a library a new version
needs, a new kernel) and **one-off steps** (a short script for a change on devices already sold: a line in
the boot settings, a setting outside the software). Either makes it an update that changes the system, and
the device takes more care with it:

1. It checks the update as usual, then **keeps a copy of its system partition** (about a third of its size,
   on the data partition on a Pi; a few minutes).
2. It marks the change as begun, where its start-up system will look (see "Whole-system updates" for how),
   then puts in the new version, runs the steps it has not run before, and installs the packages: only those
   newer than its own, from the update itself, never from the internet.
3. It **restarts to try the change**. If the changed system answers as a new version must ("Starts
   properly", above), the copy is deleted and the page says "Updated from ... to ...".
4. If it does not answer within three starts, or **the power goes off part-way**, or a step or a package
   fails, the start-up system **puts the copy back** at the next start, and the page says the device went
   back to how it was before the update, and why.

**One-off steps** are files in `device/steps/` (`device/steps/README.md` says how to write one). Every update
carries all of them; each runs once on each device that has not run it, in name order, recorded in
`/etc/companion/steps-done`. New cards record every step there is when they are built, so steps are only
ever for devices made before them. A step must be safe to run twice.

**Packages** come from the image the devices were made from, so they fit those devices. In step 1 of
"Releasing an update", fill in two more boxes:
- *os_packages*: `upgrade` for every pending fix of the image's operating system (the kernel among them), or
  some package names (`libfoo1 bar`) for those and what they need;
- *os_image*: the image's release, such as `device-image-2026.11.29` (it must be published: the devices you
  sold were made from published images).

The workflow then runs `device/os-packages.sh`, which opens the image (never changing it), refreshes its
package lists from its own sources, downloads the packages, and gives them to `release.py build
--os-packages`. The same works on your own Linux computer with `sudo ./device/os-packages.sh IMAGE FOLDER
upgrade`. An update holds at most 700 MB.

**The kernel** is the one part a copy cannot always undo: the boot partition holds one kernel, so a new kernel
that does not start at all leaves nothing to fall back to. Carry a kernel only when it is needed, and try
the update on your own device first.

## Whole-system updates

For when something has to change that no ordinary update reaches: a broken operating system, a mistake in
how the system was put together, a change too large for packages. A whole-system update holds a complete
system partition, taken from a new card image, and replaces the device's whole system with it, over Wi-Fi,
while keeping everything that is the device's own.

**What is kept:** everything the device saved (characters, memories, keys, settings: a Pi's whole data
partition, a TV box's `/var/lib/companion`), and the device's own files on the system: its settings file
(with the touch switch and a TV box's screen turn), its identity (`machine-id`, its name), its partitions'
names (`fstab`), saved Wi-Fi, the time zone, its record of one-off steps, a TV box's board and screen
settings. **What is not touched:** the boot partition (the kernel, the boot settings, the start-up system), so
the way back always works; the device keeps its kernel, with its drivers kept from the old system if the new
one has none for it (an ordinary update can bring the new system's kernel later).

**How it goes:**

```
Settings page / at night      The installer (root)                 The start-up system (next start)
download, check signature ──▶ check again; move it where only  ──▶ check its contents again
                              root can reach; check the room;      keep a copy of the system as it is
                              set the trigger; restart             put the new one in, the device's own
                                                                   files and data kept; start it
New system's first start:  answers? ── yes ──▶ confirmed: trigger off, copy deleted, "Updated the whole system"
                                  └─ no (3 starts, or 10 minutes without an answer, or an emergency shell)
                                         ──▶ the start-up system puts the copy back: "went back"
```

- **The trigger** is a word on the kernel's command line (`companion.system_update=data` or `=root`, in a Pi's
  `cmdline.txt` or a TV box's `uEnv.txt`), with `panic=10` so a kernel that fails restarts rather than
  stopping. The start-up system's step (`device/system-update/`) does nothing at all without it, so an
  ordinary start is not slowed.
- **A power cut** at any point is taken up at the next start: each step is written down before it begins,
  and the device's own files are set aside before anything is removed.
- **The new system's first starts are watched**: if it has not said it works within ten minutes, or falls
  into its emergency shell, it starts again, and each start counts. After three, the old system goes back.
- **It takes** a few minutes and several restarts; the screen says what is happening. Leave it plugged in.
- **Room:** the card needs space for the update twice over (the download and the copy of the old system);
  the device checks before it downloads, and again before it starts.

**Which devices can take one:** cards built from 2026-11-29 on, and older devices once they have installed
any ordinary update made since. That update brings the start-up part, and the installer gives it to the
device's start-up system (as a kernel update would) the first time it is needed, or at once with the next
update. A device whose software is older than that refuses a whole-system update; install the latest ordinary
update first.

**Releasing one** goes as any other update, from a different workflow. In the release desk: open **Whole-system
update**, choose the devices and **Build the whole-system update**; when it is built, **Publish…** under Builds.
In Terminal:

1. **Build it.** **Actions → Make a device image** (or **Make a TV box image**) → **Run workflow**, with a
   version newer than any update you have published, and *system_update* ticked. Build it from an ordinary
   image: not the touch edition (one whole-system update serves both editions, since the touch switch is the
   device's own), not an installer card or one with an SSH key (refused). It makes the image as usual, and
   also `companion-<version>-system.unsigned.update` under the run's *Artifacts* (2026.11.29.2: 770 MB for the Pi, 683 MB for a TV box; a few minutes to make).
2. **Publish it** from your laptop, with that run's link and what it changes:

   ```bash
   python3 device/release.py publish https://github.com/seafire220/repo/actions/runs/123456789 --notes "What changed"
   ```

   It downloads the update (700 to 800 MB), reads the whole system as it streams past (under a minute),
   checks it carries your key, the update address and the start-up part (so devices can go on updating),
   shows the kernels it has, signs it, and releases it in the right update repository. `--draft` to try it
   on your own device first, as for an ordinary update. A GitHub release file can be up to 2 GB.

Devices take whichever update is newest when they look: one that skipped a whole-system update gets the next
ordinary one instead. If the whole-system update fixed something every device needs, let later updates carry
that fix too (as packages or a step), or publish the whole-system update again with a newer version.

On a computer with Linux, `sudo python3 device/release.py build-system --image companion-2026.12.5.img`
(`--device tvbox` for a box) does step 1 from an image you built yourself.

## When updating over the internet fails

Every kind of update can also be given to a device by hand, and a card can always be written afresh.

**An update file, on the settings page.** **Device → Software → choose an update file** takes any kind of
update: ordinary, with operating-system packages, or whole-system. It is checked exactly like a downloaded
one, then **Install the update**. The file comes from the update repository's release page (each release's
*Assets*: the `.update` file), or from you. The settings page itself can be reached:
- over the home network, as usual;
- over the device's own setup network, if it cannot join one (`28-user-guide.md`, "Setting it up");
- on a Raspberry Pi, over a USB-C cable to a computer, with no network at all: **http://10.12.194.1**
  (`28-user-guide.md`, "Connecting by USB").

A whole-system update is 700 to 800 MB: the page shows it being sent, then checks it (a minute or two).

**A fresh card, when the device will not start at all.** Write the latest card image to the card again, as
for a new unit (`29-hardware-setup.md`; a TV box: its card and the toothpick, or the installer card for a box
that runs from its own memory). This always works, but it starts the device from scratch: its characters,
memories and settings are on the card. So:
1. If the settings page still opens, first **Device → Backup → Download a backup**.
2. Write the card, start it, set it up.
3. **Device → Backup → Restore from a backup**, then put the AI service keys in again (backups never hold
   keys, the password or Wi-Fi).

A fresh card made from an older image updates itself to the newest update the night after it is set up.

## TV boxes: their own updates

TV boxes (`tvbox/README.md`) have their own update repository and their own updates, kept apart from the
Raspberry Pi device's:

| | Raspberry Pi device | TV boxes |
|---|---|---|
| Update repository | [seafire220/update-repo](https://github.com/seafire220/update-repo) | [seafire220/update-repo-tv](https://github.com/seafire220/update-repo-tv) |
| The address its software carries | `device/config/update.json` | `tvbox/config/update.json` |
| Product (in each update's signed description) | `companion` | `companion-tvbox` |
| Built by | **Actions → Make an update** | **Actions → Make a TV box update** |
| The update file | `companion-<version>.update` | `companion-tvbox-<version>.update` |

- **Each refuses the other's updates**, whether found online or chosen as a file on the settings page: a
  Pi says the update "is for a TV box, not this device", and a box the same of a Pi's. Devices made before
  this change only ever took `companion` updates, so they refuse box updates too.
- **One key signs both.** Sign a TV box update exactly as a Pi's (`python3 device/release.py sign ...`):
  it says which kind it is for ("For: TV boxes") and which repository to publish it in, and refuses an
  update that would move devices to the other kind's updates.
- **A TV box update also carries the box's own files** (`tvbox/`: the screen service's drop-in and the
  screen's settings, the box's sound and HDMI-CEC services and helpers, the installer card's service and
  script, the on-box check), and the installer puts each where it belongs (a fixed list, as for the
  system files). The settings in `/etc/companion/weston.ini` and `/etc/default/companion` are never
  touched. A box's image keeps the same files with its first version, so going back restores them.
- **Versions** run separately for each kind (each device compares with what it runs), but the same
  version number for both means the same software: give a TV box update the version of the Pi update
  made from the same code.

**Where a change goes.** It is one project, built twice; the two update repositories exist so each kind of
device only ever sees updates made for it, not because the software differs. Step by step, for any file in
`device/` or `tvbox/`: [ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md](../ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md).

- **Almost everything is shared:** `core/` (conversation, voices, characters, memory, the settings page) and
  `stage/` (the screen program, one build for both). Change it once and both kinds get it with their next
  update. Updates carry these folders whole, so a new file in them needs nothing else.
- **What differs on a box is settings, not a second program:** the box's settings file (written once by
  `tvbox/install.sh`: the remote's keys, no USB connection to a computer, ...) is read by the same core. A
  feature that should behave differently on a box is a setting in `core/`.
- **`tvbox/`** holds only what a box needs instead of a Pi: the screen under Weston, its sound and HDMI-CEC
  helpers, the installer card. **`device/`** holds the shared system files (services, the updater) and the
  tools, beside the Pi's card-image builder.
- **A new system file** (a service, a helper program, a system setting) is the one case with lists to keep:
  `SYSTEM_FILES` (both kinds) or `TVBOX_FILES` (TV boxes only) in `device/release.py`, where the device's
  updater puts it (`device/updater/companion-update.py`), and the card installer (`device/install.sh` or
  `tvbox/install.sh`). Forget one, anywhere in `device/` or `tvbox/` (in a new folder too), and **Tests** fail on
  that branch and say what to add; move or rename a listed file and the build stops before anything is
  published. Settings made once with a new card, which updates must not overwrite, and the tools that never go
  on a device, are listed in that test (`core/tests/test_device_files.py`) with the reason; to change one of
  those settings on devices already sold, an update carries a one-off step.
- **Only for the Pi, or different on each.** A Pi-only system file goes with both kinds today and does nothing on a
  box (the Pi's screen-brightness rule finds no Pi screen; a box's settings turn the USB connection off); if one
  ever must not be on a box, it gets a Pi-only list like the box's. A file that must differ is either one file
  per kind, chosen by the build (as the update address is: `device/config/update.json` or
  `tvbox/config/update.json`), or a box-only override of the shared one (as `tvbox.conf` changes how a box starts
  the screen program).

**Releasing one:** as above, with **Make a TV box update** in step 2 (its artifact is
`companion-tvbox-<version>-unsigned`). `publish` then makes the release in
[seafire220/update-repo-tv](https://github.com/seafire220/update-repo-tv) by itself (by hand: tag `v<version>`,
the two files attached). Until its first release, boxes find nothing there and count themselves up to date.

## Safety

- A device installs only updates signed by your key, for its own product (`"product": "companion"` on a Raspberry Pi device, `"companion-tvbox"` on a TV box), whose contents match the signed hash, and **newer** than what it runs. That stops anyone replaying an old, signed version with a known bug, or giving one kind of device the other's software.
- The key is checked twice: by the service that downloads, and again by the root installer. The installer never trusts the service's word.
- The installer first copies an ordinary update where only root can reach it (`/data/system-update` on a Pi, `/.companion-system-update` on a TV box), and checks and installs that copy, so the service that downloaded it cannot change it in between. A whole-system update is moved there instead (it is large), and the start-up system checks its contents against the signed hash once more just before using it, when nothing else is running.
- The update file's contents are unpacked only inside the new version's folder. Paths that would escape, and links of any kind, are refused.
- Only a fixed list of system files can be installed: the device's own services, the update units, its permission rule, the updater and its start-up part (and on a TV box, its own fixed list in `tvbox/`). A version's own list may name only files in its system folder and places system files go (our own folders, and the system's folders for settings each one adds to: services, udev, polkit, NetworkManager, the system's and the log's settings, kernel options, sound; there, only a file with "companion" in its name or its folder's, never one of the operating system's own: ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md); the updater takes away only files in those places that the outgoing version listed, and never stops or takes away its own services or the two it checks. A list that does not read well, has a file it would not put in place, or leaves out the updater's own services, takes nothing away and switches nothing on. Operating-system packages and one-off steps change more, and so come with a copy of the system to go back to.
- A whole-system update must carry your key, an update address and the start-up part, or the release tool will not sign it: devices that put it in would otherwise be locked out of later updates.
- Tests never touch the computer they run on: away from a device (`COMPANION_ETC` moved), the installer neither restarts it, makes its start-up system again, nor copies or changes its system.
- The update address can be plain or hijacked; it doesn't matter. Only your signature does.
- Updates are fetched by the device, so nothing reaches into it from outside. It still answers only on its home network.

## Developers

`sudo ./device/update.sh` installs the software from a copy of this repository over SSH, as a new version
(`0.<date and time>`, older than any release, so releases still apply). `--rollback` goes back.
`device/install.sh --version V` and `build-image.sh --version V` name the version an image starts with.

`sudo python3 device/system-update/check-startup.py START_UP_SYSTEM` (`--data` for a Pi's) runs the whole-system
updater inside a card's real start-up system (`initramfs_2712`, `initramfs8` or `uInitrd` from its boot
partition) under emulation, on stand-in partitions; every image build does this. Add `--script
device/system-update/companion-system-update` to try a changed updater without building an image.

## Not done yet

- **A real Pi**: the installer has run as a real process against a stand-in system (`test_updates.py`), not on a device.
  The whole-system updater has run inside the real start-up systems of Raspberry Pi OS (busybox) and Armbian
  (klibc) under emulation, on loop-device partitions (`device/system-update/check-startup.py`, which every
  image build now runs), and on a full-size TV box system (above), but not yet on a device starting from its
  card (`15-hardware-test-plan.md`, T27–T32). Under emulation every tar it runs must run from inside the system
  it unpacks (the emulator looks names up from the folder it runs in); on a device that makes no difference.
- **A second kernel to fall back to**: a Pi could try a new kernel once with its firmware's `tryboot` and keep
  the old one until the new one has started; packages bring kernels straight in for now.
- **Updates in stages**: every device takes an update the night after it is published. Releasing to a few devices first would need a list of which ones, or a percentage in `latest.json`.
- **Telling you an update failed**: a device that went back says so on its own settings page, but nothing reports it to you.
