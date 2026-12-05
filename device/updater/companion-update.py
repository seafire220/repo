#!/usr/bin/python3
"""Install a software update, or go back to the version before (docs/32-updates.md).

Run as root by systemd (companion-update.service) when the device's service asks, by writing
/var/lib/companion/updates/request.json (and with --boot at each start, by companion-update-boot.service,
to finish or undo an update the power cut short):

    {"do": "install", "bundle": "/var/lib/companion/updates/companion-2026.11.21.update"}
    {"do": "rollback"}

The service that asks runs unprivileged, so nothing it says is trusted: the update is copied where only root
can reach it, and its signature and contents are checked again there, with the key in the installed
software.

There are two kinds of update.

An ordinary update carries the device's own software. Each version lives in /opt/companion/releases/<version>;
`current` and `previous` point at two of them, and `core`, `bin` and `share` point into `current`.
Installing puts the new version beside the running one, switches `current` to it, restarts the services and
waits for the new version to answer; if it does not, it switches back. Each switch also makes the system files
the version's own (from its system/files.json): its files put in place, the outgoing version's that it does not
have taken away (services stopped first), and services new in it switched on. Characters, memories, keys and
settings (in /var/lib/companion) are never touched. An ordinary update may also carry operating-system
packages (os/*.deb) and one-off steps (steps/*.sh, each run once on each device): then a copy of the system
partition is kept first, the change is made, and the device restarts to try it; if the changed system does
not answer within three starts, or the power is cut part-way, the start-up system puts the copy back.

A whole-system update carries a complete system partition (system.tar.xz, made from a device image). It is
checked here, kept where only root can reach it, and put in at the next start by the start-up system
(device/system-update/companion-system-update), which first keeps a copy of the system as it is. The new
system then has three starts to answer; if it does not, the copy goes back. The device's data and its own
files (saved Wi-Fi, its identity, the touch switch) are kept either way.

On a device whose system partition is read-only (so a power cut cannot damage it: docs/33-finishing.md),
the partition is made writable just while an update changes it, and read-only again after.

Only Python's own library and the openssl program are used, so an update that breaks the device's
Python packages cannot break the updater. Paths can be moved for testing with COMPANION_APP,
COMPANION_DATA, COMPANION_ETC, COMPANION_SYSTEMCTL and COMPANION_HEALTH; the whole-system parts with
COMPANION_SYSTEM_STORE, COMPANION_BOOT_CONFIG, COMPANION_CMDLINE, COMPANION_REBOOT, COMPANION_INITRAMFS_READY,
COMPANION_UPDATE_INITRAMFS, COMPANION_LIVE_ROOT and COMPANION_OS_INSTALL.
"""
import contextlib
import errno
import hashlib
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

APP = os.environ.get("COMPANION_APP", "/opt/companion")
DATA = os.environ.get("COMPANION_DATA", "/var/lib/companion")
ETC = os.environ.get("COMPANION_ETC", "/")
SYSTEMCTL = os.environ.get("COMPANION_SYSTEMCTL", "systemctl")
HEALTH = os.environ.get("COMPANION_HEALTH", "http://127.0.0.1:80/api/health")
HEALTH_WAIT = float(os.environ.get("COMPANION_HEALTH_WAIT", "150"))
STAGE_WATCH = float(os.environ.get("COMPANION_STAGE_WATCH", "20"))
MOUNT = os.environ.get("COMPANION_MOUNT", "mount")
CMDLINE = os.environ.get("COMPANION_CMDLINE", "/proc/cmdline")
REBOOT = shlex.split(os.environ.get("COMPANION_REBOOT", "systemctl reboot"))
UPDATE_INITRAMFS = shlex.split(os.environ.get("COMPANION_UPDATE_INITRAMFS", "update-initramfs"))
UPDATES = os.path.join(DATA, "updates")
SERVICES = ("companion-core", "companion-stage")
# ADDING, MOVING OR REMOVING A SYSTEM FILE? Follow ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md: these tables, the release
# tool's lists (device/release.py) and the card installers must agree. Each version's system/files.json is made from
# these tables when the update is built: it is never edited by hand.
# The system files a version may carry, and where they go.
SYSTEM_FILES = {
    "companion-core.service": "etc/systemd/system/companion-core.service",
    "companion-stage.service": "etc/systemd/system/companion-stage.service",
    "companion-update.service": "etc/systemd/system/companion-update.service",
    "companion-update.path": "etc/systemd/system/companion-update.path",
    "companion-update-boot.service": "etc/systemd/system/companion-update-boot.service",
    "50-companion.rules": "etc/polkit-1/rules.d/50-companion.rules",
    "companion-usb.service": "etc/systemd/system/companion-usb.service",
    "companion-usb-dhcp.service": "etc/systemd/system/companion-usb-dhcp.service",
    "99-companion-backlight.rules": "etc/udev/rules.d/99-companion-backlight.rules",
    # NetworkManager reads only connection files that nobody but root can read (see below).
    "companion-usb.nmconnection": "usr/lib/NetworkManager/system-connections/companion-usb.nmconnection",
    # Power-cut protection's own units (installed by images built with it).
    "companion-var-dirs.service": "etc/systemd/system/companion-var-dirs.service",
    "companion-data-check.service": "etc/systemd/system/companion-data-check.service",
    "companion-firstboot.service": "etc/systemd/system/companion-firstboot.service",
}
# The start-up system's part of whole-system updates (device/system-update/): when one of these changes, the
# start-up system is made again so it carries the new one.
STARTUP_FILES = {
    "initramfs-hook": "etc/initramfs-tools/hooks/companion-system-update",
    "initramfs-premount": "etc/initramfs-tools/scripts/local-premount/companion-system-update",
}
# A TV box's own files (tvbox/), which only TV box updates carry (system/tvbox/ in the update), and where each
# goes: the screen service's drop-in, the box's services, and its helpers.
TVBOX_FILES = {
    "tvbox.conf": ("etc/systemd/system/companion-stage.service.d/tvbox.conf", 0o644),
    "companion-tvbox-sound.service": ("etc/systemd/system/companion-tvbox-sound.service", 0o644),
    "companion-tvbox-cec.service": ("etc/systemd/system/companion-tvbox-cec.service", 0o644),
    "companion-tvbox-install.service": ("etc/systemd/system/companion-tvbox-install.service", 0o644),
    "stage-in-weston": ("usr/local/lib/companion-tvbox/stage-in-weston", 0o755),
    "companion-tvbox-screen": ("usr/local/lib/companion-tvbox/companion-tvbox-screen", 0o755),
    "companion-tvbox-sound": ("usr/local/lib/companion-tvbox/companion-tvbox-sound", 0o755),
    "companion-tvbox-cec": ("usr/local/lib/companion-tvbox/companion-tvbox-cec", 0o755),
    "companion-tvbox-install": ("usr/local/lib/companion-tvbox/companion-tvbox-install", 0o755),
    "check-on-box.sh": ("usr/local/lib/companion-tvbox/check-on-box.sh", 0o755),
}
# The services each kind of device has switched on, as its card installer leaves them. One that is new in a
# version is switched on when a device takes that version (or goes back to it); a service already there is left
# as it is (a TV box keeps the USB connection's services off).
SWITCHED_ON = {
    "pi": {"companion-core.service", "companion-stage.service", "companion-update.path", "companion-update-boot.service",
           "companion-usb.service", "companion-usb-dhcp.service"},
    "tvbox": {"companion-core.service", "companion-stage.service", "companion-update.path",
              "companion-update-boot.service", "companion-tvbox-sound.service", "companion-tvbox-cec.service",
              "companion-tvbox-install.service"},
}
# Where a version's system files may go: the only places one is ever put, or taken away from. Our own folders, and
# the system's folders for settings each one adds to (services and their changes, udev's rules and key maps, polkit,
# NetworkManager, the system's, the log's and logind's settings, kernel module options, kernel settings, files
# made at start, sound). In those shared folders, a file of ours has "companion" in its name (or its folder's), so
# a list can never name one of the operating system's own files. A new place is one more line here (and Tests).
OWN_PLACES = ("usr/local/lib/companion-tvbox/", "usr/local/lib/companion/")
SHARED_PLACES = ("etc/systemd/system/", "etc/systemd/system.conf.d/", "etc/systemd/journald.conf.d/",
                 "etc/systemd/logind.conf.d/", "etc/udev/rules.d/", "etc/udev/hwdb.d/", "etc/polkit-1/rules.d/",
                 "usr/lib/NetworkManager/system-connections/", "etc/NetworkManager/conf.d/", "etc/modprobe.d/",
                 "etc/sysctl.d/", "etc/tmpfiles.d/", "etc/alsa/conf.d/")
SYSTEM_PLACES = OWN_PLACES + SHARED_PLACES
# Never taken away or switched off, whatever a version lists: the updater's own services, and the two it checks.
KEPT_SERVICES = {"companion-update.service", "companion-update.path", "companion-update-boot.service",
                 "companion-core.service", "companion-stage.service"}
SOURCE_NAME = re.compile(r"^(tvbox/)?[A-Za-z0-9][A-Za-z0-9._-]*$")
# Where a maker reads how system files are listed, named in the notes this updater logs about a list.
HOW = "how system files are listed: ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md in the project"
UNIT_KINDS = (".service", ".path", ".timer", ".socket")
MAX_UPDATE = 700 * 1024 * 1024
# A whole system, as GitHub releases allow one file to be (2 GiB).
MAX_SYSTEM_UPDATE = 2 * 1024 * 1024 * 1024
SOFTWARE_MEMBERS = {"manifest.json", "manifest.sig", "payload.tar.gz"}
SYSTEM_MEMBERS = {"manifest.json", "manifest.sig", "system.tar.xz"}
TRIGGER = "companion.system_update"
START_TRIES = 3                      # as in companion-system-update
ROOM_MARGIN = 256 * 1024 * 1024
STEP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.sh$")
# What a copy of the running system leaves out: what is not the system, what stays in place, the stores.
COPY_EXCLUDES = ("./lost+found", "./.companion-system-update", "./.companion-keep", "./var/lib/companion/*",
                 "./proc/*", "./sys/*", "./dev/*", "./run/*", "./tmp/*", "./opt/companion/releases/*.new")


def log(message):
    print(message, flush=True)


def version_key(version):
    parts = []
    for piece in str(version or "0").replace("-", ".").replace("+", ".").split("."):
        parts.append(int(piece) if piece.isdigit() else 0)
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def installed_version():
    try:
        with open(os.path.join(APP, "core", "companion", "VERSION"), encoding="utf-8") as f:
            return f.read().strip() or "0"
    except OSError:
        return "0"


def installed_product():
    """Which kind of device this is, for updates: share/update.json's product ("companion", the Raspberry Pi
    device, when it does not say; "companion-tvbox" on a TV box)."""
    try:
        with open(os.path.join(APP, "share", "update.json"), encoding="utf-8") as f:
            product = json.load(f).get("product")
        return product if isinstance(product, str) and product else "companion"
    except (OSError, ValueError, AttributeError):
        return "companion"


def device_kind():
    return "tvbox" if installed_product() == "companion-tvbox" else "pi"


def set_status(state, **more):
    """What happened, for the settings page (written where the device's service can read it)."""
    os.makedirs(UPDATES, exist_ok=True)
    status = dict(more, state=state, time=int(time.time()))
    path = os.path.join(UPDATES, "status.json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(status, f)
    os.replace(path + ".tmp", path)
    _give_to_service(path)
    log("%s: %s" % (state, more.get("message", "")))


def _give_to_service(path):
    try:
        user = pwd.getpwnam("companion")
        os.chown(path, user.pw_uid, user.pw_gid)
    except (KeyError, PermissionError, OSError):
        pass


# ----- where root keeps updates while it works on them
def data_partition():
    """Whether the device keeps what it saves on its own data partition (a Pi with power-cut protection)."""
    try:
        with open(os.path.join(ETC, "etc", "fstab"), encoding="utf-8") as f:
            for line in f:
                fields = line.split()
                if len(fields) >= 2 and fields[0] == "LABEL=companion-data" and fields[1] == "/data":
                    return True
    except OSError:
        pass
    return False


def store_where():
    """Where whole-system updates are kept, as the start-up system is told: "data" or "root"."""
    return "data" if data_partition() else "root"


def system_store():
    """Root's own folder for updates being worked on: on the data partition if the device has one (so the
    read-only system stays as it is), else at the top of the system partition."""
    if os.environ.get("COMPANION_SYSTEM_STORE"):
        return os.environ["COMPANION_SYSTEM_STORE"]
    if data_partition():
        return os.path.join(ETC, "data", "system-update")
    return os.path.join(ETC, ".companion-system-update")


def open_store():
    """The store, made if need be, and only if nobody but this user (root) can reach it."""
    store = system_store()
    os.makedirs(store, mode=0o700, exist_ok=True)
    info = os.lstat(store)
    if not os.path.isdir(store) or os.path.islink(store) or info.st_uid != os.getuid():
        raise ValueError("the folder for updates (%s) is not root's own" % store)
    os.chmod(store, 0o700)
    return store


def _fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_file(path, data, mode=0o600):
    """`data` (bytes) into `path` in one step, on the card before it returns."""
    tmp = path + ".new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_dir(os.path.dirname(path))


STATE_FIELDS = ("STATE", "VERSION", "BUNDLE", "SHA256", "ATTEMPTS", "RESTORES")


def read_state(store):
    """The start-up system's state (companion-system-update reads and writes the same file), or None."""
    path = os.path.join(store, "state")
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    state = {"STATE": "", "VERSION": "", "BUNDLE": "", "SHA256": "", "ATTEMPTS": "0", "RESTORES": "0"}
    for line in lines:
        key, _, value = line.partition("=")
        if key in state:
            state[key] = value
    return state


def write_state(store, **values):
    state = {"STATE": "", "VERSION": "", "BUNDLE": "", "SHA256": "", "ATTEMPTS": "0", "RESTORES": "0"}
    state.update({k: str(v) for k, v in values.items()})
    write_file(os.path.join(store, "state"), "".join("%s=%s\n" % (k, state[k]) for k in STATE_FIELDS).encode())
    return state


def read_info(store):
    try:
        with open(os.path.join(store, "info.json"), encoding="utf-8") as f:
            info = json.load(f)
        return info if isinstance(info, dict) else {}
    except (OSError, ValueError):
        return {}


def write_info(store, **info):
    write_file(os.path.join(store, "info.json"), json.dumps(info).encode())


def tidy_store(store, keep_log=True):
    """Everything an update left in the store removed (its log kept, as last-log, for a later look)."""
    for name in os.listdir(store):
        path = os.path.join(store, name)
        if name == "log" and keep_log:
            os.replace(path, os.path.join(store, "last-log"))
        elif name == "last-log":
            continue
        elif os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            _remove(path)
    os.sync()


def _last_log_line(store):
    for name in ("log", "last-log"):
        try:
            with open(os.path.join(store, name), encoding="utf-8", errors="replace") as f:
                lines = [line.strip() for line in f if line.strip()]
            if lines:
                return lines[-1].split(" ", 2)[-1]
        except OSError:
            pass
    return ""


def placed(bundle, limit):
    """The update the service left in its folder (its real path), if it is there and not too large."""
    real = os.path.realpath(bundle)
    if os.path.dirname(real) != os.path.realpath(UPDATES) or not real.endswith(".update"):
        raise ValueError("the update is not where updates are kept")
    if os.path.islink(bundle) or not os.path.isfile(real) or os.path.getsize(real) > limit:
        raise ValueError("the update file is missing or too large")
    return real


def _copy_into(real, target, limit):
    with open(real, "rb") as src:
        fd = os.open(target + ".part", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as dst:
            copied = 0
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                copied += len(chunk)
                if copied > limit:
                    raise ValueError("the update file is too large")
                dst.write(chunk)
            dst.flush()
            os.fsync(dst.fileno())
    os.replace(target + ".part", target)


def take_bundle(real, store):
    """An ordinary update copied into root's store, so the service (which owns the original) cannot change it
    while it is checked and installed. Returns the copy's path."""
    copy = os.path.join(store, "incoming.update")
    _copy_into(real, copy, MAX_UPDATE)
    return copy


def take_system_bundle(real, store):
    """A whole-system update moved into root's store (it is large: moved, not copied) and made root's. The
    service could still hold the file open, so the start-up system checks its contents again before using
    it, when nothing else runs. Returns its new path."""
    target = os.path.join(store, "incoming-system.update")
    try:
        os.rename(real, target)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        # On a Pi the service's folder is the data partition's own folder seen in a second place
        # (/var/lib/companion is /data/companion): there the same file moves without a copy.
        alternative = os.path.join(ETC, "data", "companion", os.path.relpath(real, os.path.realpath(DATA)))
        if os.path.isfile(alternative) and os.path.samefile(alternative, real):
            os.rename(alternative, target)
        else:
            _copy_into(real, target, MAX_SYSTEM_UPDATE)
            _remove(real)
    if os.getuid() == 0:
        os.chown(target, 0, 0)
    os.chmod(target, 0o600)
    return target


def bundle_kind(path):
    """"system" for a whole-system update, "software" for an ordinary one (by what the file holds)."""
    try:
        with tarfile.open(path, "r:") as archive:
            names = set(archive.getnames())
    except (OSError, tarfile.TarError):
        return "software"
    return "system" if names == SYSTEM_MEMBERS else "software"


# ----- checking an update
def _signed_manifest(archive, members):
    key = os.path.join(APP, "share", "update-key.pem")
    if not os.path.isfile(key):
        raise ValueError("this software has no key to check updates with")
    manifest_bytes = archive.extractfile(members["manifest.json"]).read(65536)
    signature = archive.extractfile(members["manifest.sig"]).read(1024)
    with tempfile.TemporaryDirectory() as d:
        for name, data in (("m", manifest_bytes), ("s", signature)):
            with open(os.path.join(d, name), "wb") as f:
                f.write(data)
        done = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", key, "-rawin",
                               "-in", os.path.join(d, "m"), "-sigfile", os.path.join(d, "s")],
                              capture_output=True, timeout=60)
    if done.returncode != 0:
        raise ValueError("the update is not signed by this device's maker")
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    if not isinstance(manifest, dict) or manifest.get("product") != installed_product() or manifest.get("format") != 1:
        raise ValueError("the update is not for this device (it is for %s)" % (
            manifest.get("product") if isinstance(manifest, dict) else "?"))
    if version_key(manifest.get("version")) <= version_key(installed_version()):
        raise ValueError("the update is not newer than the installed software")
    if manifest.get("min_version") and version_key(manifest["min_version"]) > version_key(installed_version()):
        raise ValueError("the update needs version %s or later installed first" % manifest["min_version"])
    return manifest


def _member_sha256(archive, member):
    digest = hashlib.sha256()
    handle = archive.extractfile(member)
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _members(archive, expected):
    members = {m.name: m for m in archive.getmembers()}
    if set(members) != expected or not all(m.isfile() for m in members.values()):
        raise ValueError("the update file is not laid out as an update")
    return members


def verify(path):
    """An ordinary update's manifest, after checking everything; raises ValueError saying why not."""
    with tarfile.open(path, "r:") as archive:
        members = _members(archive, SOFTWARE_MEMBERS)
        manifest = _signed_manifest(archive, members)
        if manifest.get("kind", "software") != "software":
            raise ValueError("the update is not laid out as its description says")
        if _member_sha256(archive, members["payload.tar.gz"]) != manifest.get("payload_sha256"):
            raise ValueError("the update's contents do not match its signature")
    for name in manifest.get("steps") or []:
        if not isinstance(name, str) or not STEP_NAME.match(name):
            raise ValueError("the update names a step strangely (%r)" % (name,))
    return manifest


def verify_system(path):
    """A whole-system update's manifest, after checking everything; raises ValueError saying why not."""
    with tarfile.open(path, "r:") as archive:
        members = _members(archive, SYSTEM_MEMBERS)
        manifest = _signed_manifest(archive, members)
        if manifest.get("kind") != "system":
            raise ValueError("the update is not laid out as its description says")
        digest = manifest.get("system_sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("the update's description has no proper check of its contents")
        if _member_sha256(archive, members["system.tar.xz"]) != digest:
            raise ValueError("the update's contents do not match its signature")
    return manifest


def unpack(bundle, target):
    """The payload into `target`, refusing anything that would land outside it."""
    with tarfile.open(bundle, "r:") as archive:
        payload = archive.extractfile("payload.tar.gz")
        with tempfile.TemporaryFile() as tmp:
            shutil.copyfileobj(payload, tmp)
            tmp.seek(0)
            with tarfile.open(fileobj=tmp, mode="r:gz") as inner:
                for member in inner.getmembers():
                    name = member.name
                    if name.startswith("/") or ".." in name.split("/") or member.isdev() or \
                            (member.issym() or member.islnk()):
                        raise ValueError("the update holds an unsafe path (%s)" % name)
                if hasattr(tarfile, "data_filter"):
                    inner.extractall(target, filter="data")
                else:
                    inner.extractall(target)
    if not os.path.isfile(os.path.join(target, "core", "companion", "__main__.py")):
        raise ValueError("the update has no core service in it")
    stage = os.path.join(target, "bin", "stage")
    if not os.path.isfile(stage):
        raise ValueError("the update has no stage program in it")
    os.chmod(stage, 0o755)


def payload_files(bundle, names, folder):
    """Some of an update's files (payload paths in `names`) into `folder`, by their base names."""
    with tarfile.open(bundle, "r:") as archive:
        payload = archive.extractfile("payload.tar.gz")
        with tarfile.open(fileobj=payload, mode="r|gz") as inner:
            for member in inner:
                if member.name in names and member.isfile():
                    target = os.path.join(folder, os.path.basename(member.name))
                    with inner.extractfile(member) as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.chmod(target, 0o755)


# ----- the layout of versions
def link(path, target):
    """Point `path` at `target`, replacing what was there in one step."""
    tmp = path + ".new-link"
    if os.path.lexists(tmp):
        os.remove(tmp)
    os.symlink(target, tmp)
    os.replace(tmp, path)


def ensure_layout():
    """Software installed before updates existed (core, bin and share as plain folders) becomes the
    first version under releases/."""
    os.makedirs(os.path.join(APP, "releases"), exist_ok=True)
    if os.path.islink(os.path.join(APP, "current")):
        return
    version = installed_version()
    release = os.path.join(APP, "releases", version)
    os.makedirs(release, exist_ok=True)
    for part in ("core", "bin", "share"):
        here = os.path.join(APP, part)
        if os.path.isdir(here) and not os.path.islink(here):
            os.rename(here, os.path.join(release, part))
    link(os.path.join(APP, "current"), os.path.join("releases", version))
    for part in ("core", "bin", "share"):
        link(os.path.join(APP, part), os.path.join("current", part))


def release_of(name):
    path = os.path.join(APP, name)
    return os.path.realpath(path) if os.path.islink(path) else None


def _install_file(source, target, mode):
    """`source` copied to `target` (in one step) unless it is already there; whether it changed."""
    if os.path.isfile(target) and _same(source, target) and (os.stat(target).st_mode & 0o777) == mode:
        return False
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copyfile(source, target + ".new")
    os.chmod(target + ".new", mode)
    os.replace(target + ".new", target)
    return True


def install_startup_files(folder):
    """The start-up system's part of whole-system updates from `folder` (a version's system folder), and
    the start-up system made again if any of it changed. Raises ValueError if that fails."""
    changed = False
    script = os.path.join(folder, "companion-system-update")
    if os.path.isfile(script) and not os.path.islink(script):
        changed |= _install_file(script, os.path.join(APP, "updater", "companion-system-update"), 0o755)
    for name, destination in STARTUP_FILES.items():
        source = os.path.join(folder, name)
        if os.path.isfile(source) and not os.path.islink(source):
            changed |= _install_file(source, os.path.join(ETC, destination), 0o755)
    if changed:
        make_startup_system()
    return changed


def real_system():
    """Whether this runs on the device itself (tests move ETC elsewhere, and must never touch the computer they
    run on: its start-up system, its mounts, or a restart)."""
    return ETC == "/"


def make_startup_system(kernel="all"):
    """The start-up system made again (for `kernel`, or every kernel that has one), as a kernel update does.
    Raises ValueError if that fails."""
    if not real_system() and "COMPANION_UPDATE_INITRAMFS" not in os.environ:
        log("not the device itself: the start-up system is left as it is")
        return
    try:
        with boot_writable():
            done = subprocess.run(UPDATE_INITRAMFS + ["-u", "-k", kernel], capture_output=True, text=True,
                                  timeout=1800)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError("the start-up system could not be made again: %s" % error)
    if done.returncode != 0:
        raise ValueError("the start-up system could not be made again: %s" % done.stderr.strip()[-300:])
    log("the start-up system was made again with the whole-system updater")


def system_files_list(kind):
    """The system files a version for `kind` ("pi" or "tvbox") puts on the device, as the version lists them in
    its system/files.json: [{"source": its name in system/, "path": its place, "mode", "enable": switched on}]."""
    files = [{"source": name, "path": path, "mode": 0o600 if name.endswith(".nmconnection") else 0o644}
             for name, path in SYSTEM_FILES.items()]
    if kind == "tvbox":
        files += [{"source": "tvbox/" + name, "path": path, "mode": mode} for name, (path, mode) in TVBOX_FILES.items()]
    for entry in files:
        if _unit_of(entry["path"]) in SWITCHED_ON.get(kind, ()):
            entry["enable"] = True
    return files


def _unit_of(path):
    """The service a system file is (its name), if it is one: a unit in etc/systemd/system itself."""
    folder, name = os.path.split(path)
    return name if folder == "etc/systemd/system" and name.endswith(UNIT_KINDS) else None


def _good_entry(entry):
    """Whether a listed system file is one this updater puts in place: a plain name in the version's system folder,
    going to one of the places system files go (in a shared one, with "companion" in its name or its folder's), with
    a mode a system file has."""
    if not isinstance(entry, dict):
        return False
    path, source, mode = entry.get("path"), entry.get("source"), entry.get("mode")
    if not (isinstance(path, str) and isinstance(source, str) and isinstance(mode, int) and not isinstance(mode, bool)
            and mode in (0o600, 0o644, 0o755) and bool(SOURCE_NAME.match(source)) and path == os.path.normpath(path)
            and not os.path.isabs(path) and ".." not in path.split("/")):
        return False
    place = next((p for p in SYSTEM_PLACES if path.startswith(p)), None)
    below = path[len(place):] if place else ""
    return bool(below) and (place in OWN_PLACES or "companion" in below)


def system_files_of(release):
    """The system files `release` (a version's folder) puts on the device, and whether that is its own whole list:
    (files, own). `own` only when the version's system/files.json reads well and every file in it is one this
    updater puts in place: only then are files taken away and services switched on, coming from or going to it.
    Otherwise (a version made before versions listed theirs, or a list that does not read well), the files of this
    updater's own list that the version has, which are only put in place. (None, False) without a system folder
    (software installed before updates existed)."""
    if not release:
        return None, False
    folder = os.path.join(release, "system")
    listed = os.path.join(folder, "files.json")
    if os.path.isfile(listed) and not os.path.islink(listed):
        try:
            with open(listed, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("format") == 1 and isinstance(data.get("files"), list):
                files = [entry for entry in data["files"] if _good_entry(entry)]
                if len(files) == len(data["files"]):
                    return files, True
                log("note: %s lists files this updater does not put in place; nothing is taken away (%s)" % (listed, HOW))
        except (OSError, ValueError, AttributeError):
            log("note: %s cannot be read; nothing is taken away (%s)" % (listed, HOW))
    if not os.path.isdir(folder):
        return None, False
    return [entry for entry in system_files_list(device_kind())
            if os.path.isfile(os.path.join(folder, entry["source"]))], False


def install_system_files(release, previous=None):
    """The version's own system files (services, permissions, the updater; and on a TV box its own files),
    where they belong. Coming from `previous` (the version that ran until now), the files it had that `release`
    does not are taken away (a service stopped and switched off first), and the services new in `release` are
    switched on: the system's files are always the running version's own, going forward or back."""
    folder = os.path.join(release, "system")
    changed = False
    incoming, incoming_own = system_files_of(release)
    outgoing, outgoing_own = None, False
    if previous and os.path.realpath(previous) != os.path.realpath(release):
        outgoing, outgoing_own = system_files_of(previous)
    if os.path.isdir(folder):
        for entry in incoming or []:
            source = os.path.join(folder, entry["source"])
            if not os.path.isfile(source) or os.path.islink(source):
                continue
            changed |= _install_file(source, os.path.join(ETC, entry["path"]), entry["mode"])
        updater = os.path.join(folder, "companion-update.py")
        if os.path.isfile(updater):
            own = os.path.join(APP, "updater", "companion-update.py")
            os.makedirs(os.path.dirname(own), exist_ok=True)
            if not (os.path.isfile(own) and _same(updater, own)):
                shutil.copyfile(updater, own + ".new")
                os.chmod(own + ".new", 0o755)
                os.replace(own + ".new", own)
        try:
            install_startup_files(folder)
        except ValueError as error:
            log("note: %s" % error)          # the software itself still works; whole-system updates wait
    switch_on = []
    had = {entry["path"] for entry in outgoing or []}
    have = {entry["path"] for entry in incoming or []}
    if incoming_own and outgoing_own and {p for p in had if _unit_of(p) in KEPT_SERVICES} - have:
        log("note: this version's list leaves out the updater's own services; nothing is taken away (%s)" % HOW)
    elif incoming_own and outgoing_own:
        for path in sorted(had - have):
            unit = _unit_of(path)
            if unit in KEPT_SERVICES:
                continue
            if unit:
                systemctl("disable", "--now", unit)
            target = os.path.join(ETC, path)
            if os.path.isfile(target) or os.path.islink(target):
                os.remove(target)
                changed = True
                log("took away %s, which this version does not have" % path)
        switch_on = [_unit_of(entry["path"]) for entry in incoming
                     if entry.get("enable") is True and entry["path"] not in had and _unit_of(entry["path"])]
    if changed:
        systemctl("daemon-reload")
    for unit in switch_on:
        systemctl("enable", "--now", unit)
        log("switched on %s, which this version has and the one before did not" % unit)


def _same(a, b):
    with open(a, "rb") as fa, open(b, "rb") as fb:
        return fa.read() == fb.read()


def install_wheels(release):
    """Python packages the version needs, from wheels it carries (never from the internet)."""
    requirements = os.path.join(release, "requirements.txt")
    wheels = os.path.join(release, "wheels")
    if not (os.path.isfile(requirements) and os.path.isdir(wheels)):
        return
    pip = os.path.join(APP, "venv", "bin", "pip")
    done = subprocess.run([pip, "install", "--no-index", "--find-links", wheels, "-r", requirements],
                          capture_output=True, text=True, timeout=1800)
    if done.returncode != 0:
        raise ValueError("its Python packages did not install: %s" % done.stderr.strip()[-300:])


def install_models(release):
    """Models a version brings (models/<name>), for devices made before it needed them: put where the
    device keeps its models, if not there already, and given to the service's user."""
    folder = os.path.join(release, "models")
    if not os.path.isdir(folder):
        return
    target_root = os.path.join(DATA, "models")
    os.makedirs(target_root, exist_ok=True)
    for name in sorted(os.listdir(folder)):
        source, target = os.path.join(folder, name), os.path.join(target_root, name)
        if os.path.isdir(source) and not os.path.exists(target):
            shutil.copytree(source, target + ".new")
            os.replace(target + ".new", target)
            for root, dirs, files in os.walk(target):
                for item in [root] + [os.path.join(root, f) for f in files]:
                    _give_to_service(item)
    shutil.rmtree(folder, ignore_errors=True)             # kept once, in the data folder


def systemctl(*args):
    return subprocess.run([SYSTEMCTL] + list(args), capture_output=True, text=True, timeout=120)


def switch_to(release, restart=True):
    """Make `release` the running version: its system files (in place of the outgoing version's), `current`, the
    services restarted."""
    install_system_files(release, release_of("current"))
    link(os.path.join(APP, "current"), os.path.relpath(release, APP))
    for part in ("core", "bin", "share"):
        if not os.path.islink(os.path.join(APP, part)):
            link(os.path.join(APP, part), os.path.join("current", part))
    if restart:
        systemctl("restart", *SERVICES)


def healthy(version):
    """Whether the version answers: the core says it is that version, and the screen program stays up."""
    deadline = time.time() + HEALTH_WAIT
    answered = False
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(HEALTH, timeout=5) as r:
                data = json.loads(r.read().decode("utf-8"))
            if data.get("ok") and data.get("version") == version:
                answered = True
                break
        except Exception:
            pass
        time.sleep(2)
    if not answered:
        return False, "the new version's service did not answer"
    before = _restarts("companion-stage")
    time.sleep(STAGE_WATCH)
    after = _restarts("companion-stage")
    active = systemctl("is-active", "companion-stage").stdout.strip()
    if active != "active" or after - before > 1:
        return False, "the new version's screen program kept stopping"
    return True, ""


def _restarts(unit):
    out = systemctl("show", "-p", "NRestarts", "--value", unit).stdout.strip()
    return int(out) if out.isdigit() else 0


def prune(keep):
    """Remove versions other than those kept (the running one and the one before)."""
    folder = os.path.join(APP, "releases")
    keep = {os.path.realpath(k) for k in keep if k}
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if os.path.realpath(path) not in keep and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)


def _read_only(path="/", mounts="/proc/mounts"):
    """Whether the file system mounted at `path` is mounted read-only."""
    read_only = False
    try:
        with open(mounts, encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 4 and parts[1] == path:
                    read_only = "ro" in parts[3].split(",")      # the last mount there counts
    except OSError:
        pass
    return read_only


@contextlib.contextmanager
def writable(path):
    """The file system mounted at `path` writable while an update changes it, if it is read-only, and
    read-only again after. (Only on the real system: tests move ETC elsewhere.)"""
    was = ETC == "/" and _read_only(path)
    if was:
        subprocess.run([MOUNT, "-o", "remount,rw", path], check=True)
        log("made %s writable for the update" % path)
    try:
        yield
    finally:
        if was:
            os.sync()
            if subprocess.run([MOUNT, "-o", "remount,ro", path]).returncode == 0:
                log("%s is read-only again" % path)
            else:
                log("%s stays writable until the next start" % path)


def system_writable():
    return writable("/")


def boot_folder():
    """Where the boot partition is mounted: a Pi's /boot/firmware, or a TV box's /boot."""
    firmware = os.path.join(ETC, "boot", "firmware")
    if device_kind() == "pi" and os.path.isdir(firmware):
        return firmware
    return os.path.join(ETC, "boot")


def boot_writable():
    return writable(boot_folder())


# ----- telling the start-up system: the kernel's command line
def boot_config():
    """The file the kernel's command line is read from: a Pi's cmdline.txt, or a TV box's uEnv.txt (its
    APPEND line)."""
    if os.environ.get("COMPANION_BOOT_CONFIG"):
        return os.environ["COMPANION_BOOT_CONFIG"]
    if device_kind() == "tvbox":
        return os.path.join(boot_folder(), "uEnv.txt")
    return os.path.join(boot_folder(), "cmdline.txt")


def _edit_words(words, add, drop_panic):
    words = [w for w in words if not w.startswith(TRIGGER + "=")]
    if drop_panic and "panic=10" in words:
        words.remove("panic=10")
    if add:
        words.append("%s=%s" % (TRIGGER, add))
    return words


def edit_command_line(text, add=None, drop_panic=False, uenv=False):
    """The boot configuration's text with the trigger added (add="data" or "root") or taken away, and
    panic=10 (start again after a kernel panic) added with it if no panic= is there, or taken away again.
    Returns (text, whether panic=10 was added)."""
    added_panic = False
    if uenv:
        lines = text.split("\n")
        for i, line in enumerate(lines):
            if line.startswith("APPEND="):
                words = line[len("APPEND="):].split()
                added_panic = bool(add) and not any(w.startswith("panic=") for w in words)
                words = _edit_words(words, add, drop_panic)
                if added_panic:
                    words.append("panic=10")
                lines[i] = "APPEND=" + " ".join(words)
                break
        else:
            raise ValueError("the boot settings (uEnv.txt) have no APPEND line")
        new = "\n".join(lines)
    else:
        words = text.split()
        added_panic = bool(add) and not any(w.startswith("panic=") for w in words)
        words = _edit_words(words, add, drop_panic)
        if added_panic:
            words.append("panic=10")
        new = " ".join(words) + "\n"
    if not any(w.startswith("root=") for w in words):
        raise ValueError("the boot settings do not name the system partition; they were left alone")
    return new, added_panic


def set_trigger(store, where):
    path = boot_config()
    with open(path, encoding="utf-8") as f:
        text = f.read()
    new, added_panic = edit_command_line(text, add=where, uenv=path.endswith("uEnv.txt"))
    if added_panic:
        write_file(os.path.join(store, "panic-added"), b"1\n")
    with boot_writable():
        write_file(path, new.encode("utf-8"), 0o644)
    log("the next start puts in or checks the update (%s)" % os.path.basename(path))


def clear_trigger(store):
    path = boot_config()
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return
    drop = os.path.isfile(os.path.join(store, "panic-added"))
    new, _ = edit_command_line(text, add=None, drop_panic=drop, uenv=path.endswith("uEnv.txt"))
    if new != text:
        with boot_writable():
            write_file(path, new.encode("utf-8"), 0o644)
    _remove(os.path.join(store, "panic-added"))


def trigger_in_config():
    try:
        with open(boot_config(), encoding="utf-8") as f:
            return (TRIGGER + "=") in f.read()
    except OSError:
        return False


def started_with_trigger():
    """Whether this start had the trigger (so the start-up system looked at the update)."""
    try:
        with open(CMDLINE, encoding="utf-8") as f:
            return any(w.startswith(TRIGGER + "=") for w in f.read().split())
    except OSError:
        return False


def initramfs_ready():
    """Whether the start-up system this kernel starts with carries the whole-system updater."""
    if os.environ.get("COMPANION_INITRAMFS_READY"):
        return os.environ["COMPANION_INITRAMFS_READY"] == "yes"
    release = os.uname().release
    boot = boot_folder()
    if release.endswith("-2712"):
        files = [os.path.join(boot, "initramfs_2712")]
    elif release.endswith("-v8"):
        files = [os.path.join(boot, "initramfs8")]
    else:
        files = [os.path.join(boot, "initrd.img-" + release), os.path.join(ETC, "boot", "initrd.img-" + release)]
    for path in files:
        if not os.path.isfile(path):
            continue
        try:
            done = subprocess.run(["lsinitramfs", path], capture_output=True, text=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return "companion/system-update" in done.stdout.split()
    return False


def reboot():
    if not real_system() and "COMPANION_REBOOT" not in os.environ:
        log("not the device itself: no restart")
        return
    log("restarting")
    os.sync()
    subprocess.run(REBOOT)


# ----- room
def _tree_size(path):
    total = 0
    for root, dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_blocks * 512
            except OSError:
                pass
    return total


def check_room(store, new_system=0):
    """Whether there is room for a copy of the system as it is (and for `new_system` bytes of a new one in
    its place). Raises ValueError saying how much more is needed."""
    system, keep = os.statvfs(ETC), os.statvfs(store)
    used = (system.f_blocks - system.f_bfree) * system.f_frsize
    same = os.stat(store).st_dev == os.stat(ETC).st_dev
    if os.environ.get("COMPANION_SYSTEM_SIZE"):            # tests: their folders share a disk with much else
        old_system = int(os.environ["COMPANION_SYSTEM_SIZE"])
    else:
        staying = (_tree_size(DATA) if os.stat(DATA).st_dev == os.stat(ETC).st_dev else 0) if os.path.isdir(DATA) else 0
        if same:
            staying += _tree_size(store)
        old_system = max(0, used - staying)
    copy = old_system // 2                      # xz's quick setting makes a system about a third of its size
    free = keep.f_bfree * keep.f_frsize
    short = copy + ROOM_MARGIN - free
    if same and new_system:
        short = max(short, copy + new_system - old_system + ROOM_MARGIN - free)
    if short > 0:
        raise ValueError("there is not enough room on the card for a copy of the system (about %d MB more is "
                         "needed)" % (short // 1000000 + 1))
    if not same and new_system and new_system + ROOM_MARGIN > system.f_blocks * system.f_frsize:
        raise ValueError("the new system (%d MB) does not fit this card's system partition" % (new_system // 1000000))


@contextlib.contextmanager
def live_root():
    """The system partition on its own (a second view of it, without what is mounted on top), to copy or
    change it. Tests give a folder instead (COMPANION_LIVE_ROOT)."""
    if os.environ.get("COMPANION_LIVE_ROOT"):
        yield os.environ["COMPANION_LIVE_ROOT"]
        return
    if not real_system():
        raise ValueError("not the device itself: its system partition is not copied or changed")
    point = "/run/companion-update/root"
    os.makedirs(point, exist_ok=True)
    subprocess.run([MOUNT, "--bind", "/", point], check=True)
    try:
        yield point
    finally:
        subprocess.run(["umount", point])


def safety_copy(store):
    """A copy of the system partition as it is (previous.tar.xz in the store), for the start-up system to put
    back if a change to it goes wrong."""
    target = os.path.join(store, "previous.tar.xz")
    if os.path.isfile(target):
        return
    with live_root() as root:
        args = ["tar", "--numeric-owner", "--xattrs", "--xattrs-include=*", "--acls", "-C", root, "-cf", "-"]
        args += ["--exclude=%s" % e for e in COPY_EXCLUDES] + ["."]
        with open(target + ".part", "wb") as out:
            tar = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            xz = subprocess.Popen(["xz", "-T0", "-1"], stdin=tar.stdout, stdout=out, stderr=subprocess.PIPE)
            tar.stdout.close()
            xz_err = xz.communicate()[1]
            tar_err = tar.stderr.read()
            tar.wait()
            out.flush()
            os.fsync(out.fileno())
    # tar says 1 when a file changed while it was read (logs on a running system): the copy still serves.
    if tar.returncode not in (0, 1) or xz.returncode != 0:
        _remove(target + ".part")
        raise ValueError("a copy of the system could not be made: %s" % (
            (tar_err or xz_err).decode("utf-8", "replace").strip()[-300:]))
    os.replace(target + ".part", target)
    _fsync_dir(store)


# ----- one-off steps and operating-system packages (ordinary updates that change the system)
def steps_done():
    try:
        with open(os.path.join(ETC, "etc", "companion", "steps-done"), encoding="utf-8") as f:
            return {line.strip() for line in f if line.strip()}
    except OSError:
        return set()


def pending_steps(manifest):
    done = steps_done()
    return [name for name in sorted(manifest.get("steps") or []) if name not in done]


def run_steps(release, names):
    """The version's one-off steps not yet run on this device, in order, each recorded once it worked.
    Raises ValueError for one that fails."""
    record = os.path.join(ETC, "etc", "companion", "steps-done")
    os.makedirs(os.path.dirname(record), exist_ok=True)
    for name in names:
        path = os.path.join(release, "steps", name)
        if not STEP_NAME.match(name) or not os.path.isfile(path):
            raise ValueError("the update's step %s is missing" % name)
        env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "COMPANION_KIND": device_kind(),
               "COMPANION_BOOT": boot_folder(), "COMPANION_RELEASE": release, "COMPANION_DATA": DATA,
               "COMPANION_ROOT": ETC, "COMPANION_APP": APP, "COMPANION_VERSION": installed_version()}
        log("running the one-off step %s" % name)
        with boot_writable():
            done = subprocess.run(["/bin/sh", "-e", path], env=env, capture_output=True, text=True, timeout=1800)
        if done.returncode != 0:
            raise ValueError("the one-off step %s did not work: %s" % (name, (done.stderr or done.stdout).strip()[-300:]))
        with open(record, "a", encoding="utf-8") as f:
            f.write(name + "\n")
            f.flush()
            os.fsync(f.fileno())


def _deb_field(deb, field):
    done = subprocess.run(["dpkg-deb", "-f", deb, field], capture_output=True, text=True, timeout=60)
    return done.stdout.strip()


@contextlib.contextmanager
def system_chroot(root):
    """`root` (the system partition on its own) ready to install packages in: the kernel's file systems, a
    fresh /run and /tmp, the boot partition, and no services started from inside."""
    mounts = []
    policy = os.path.join(root, "usr", "sbin", "policy-rc.d")
    modules = os.path.join(root, "etc", "initramfs-tools", "conf.d", "zz-companion-update.conf")
    made_policy = False
    try:
        for kind, source, point in (("proc", "proc", "proc"), ("sysfs", "sysfs", "sys"), ("bind", "/dev", "dev"),
                                    ("bind", "/dev/pts", "dev/pts"), ("tmpfs", "tmpfs", "run"),
                                    ("tmpfs", "tmpfs", "tmp"), ("bind", boot_folder(), os.path.relpath(boot_folder(), ETC))):
            target = os.path.join(root, point)
            os.makedirs(target, exist_ok=True)
            args = [MOUNT, "--bind", source, target] if kind == "bind" else [MOUNT, "-t", kind, source, target]
            subprocess.run(args, check=True)
            mounts.append(target)
        if not os.path.lexists(policy):
            with open(policy, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n# Character device: no services started while an update installs packages.\nexit 101\n")
            os.chmod(policy, 0o755)
            made_policy = True
        # A kernel among the packages makes its start-up system here, where working out which drivers a start
        # needs (MODULES=dep) is not to be trusted: it carries most drivers instead, as the image's own does.
        os.makedirs(os.path.dirname(modules), exist_ok=True)
        with open(modules, "w", encoding="utf-8") as f:
            f.write("# Character device: while an update installs packages (device/updater/companion-update.py)\n"
                    "MODULES=most\n")
        yield root
    finally:
        _remove(modules)
        if made_policy:
            _remove(policy)
        for target in reversed(mounts):
            if subprocess.run(["umount", target], capture_output=True).returncode != 0:
                subprocess.run(["umount", "-l", target], capture_output=True)


def install_os_packages(release):
    """The operating-system packages the version carries (os/*.deb), those newer than the device's own, put
    in with apt in the system partition itself (never from the internet). Returns how many went in. Raises
    ValueError if apt fails."""
    folder = os.path.join(release, "os")
    if not os.path.isdir(folder):
        return 0
    debs = sorted(os.path.join(folder, name) for name in os.listdir(folder) if name.endswith(".deb"))
    if not debs:
        return 0
    if os.environ.get("COMPANION_OS_INSTALL"):            # tests: a stand-in for apt
        done = subprocess.run(shlex.split(os.environ["COMPANION_OS_INSTALL"]) + debs, capture_output=True, text=True)
        if done.returncode != 0:
            raise ValueError("the operating system's packages did not install: %s" % done.stderr.strip()[-300:])
        return len(debs)
    if not real_system():
        raise ValueError("not the device itself: no packages are installed")
    with live_root() as root, system_chroot(root):
        def inside(*args, **kw):
            return subprocess.run(["chroot", root] + list(args), capture_output=True, text=True, **kw)
        wanted = []
        for deb in debs:
            name, version, arch = (_deb_field(deb, f) for f in ("Package", "Version", "Architecture"))
            query = name if arch == "all" else "%s:%s" % (name, arch)
            have = inside("dpkg-query", "-W", "-f=${Version} ${db:Status-Status}", query).stdout.split()
            if len(have) < 2 or have[1] != "installed" or \
                    inside("dpkg", "--compare-versions", version, "gt", have[0]).returncode == 0:
                wanted.append(deb)
        if not wanted:
            return 0
        auto = set(inside("apt-mark", "showauto").stdout.split())
        env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "DEBIAN_FRONTEND": "noninteractive",
               "APT_LISTCHANGES_FRONTEND": "none"}
        # No package sources at all: apt works only with what is installed and what the update carries, and
        # reaches nothing on the internet.
        os.makedirs(os.path.join(root, "run", "companion-no-sources"), exist_ok=True)
        done = inside("apt-get", "install", "-y", "-o", "Dir::Etc::SourceList=/dev/null",
                      "-o", "Dir::Etc::SourceParts=/run/companion-no-sources", "-o", "APT::Sandbox::User=root",
                      "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold", *wanted,
                      env=env, timeout=3600)
        if done.returncode != 0:
            raise ValueError("the operating system's packages did not install: %s" % (
                done.stderr or done.stdout).strip()[-400:])
        installed = set(inside("dpkg-query", "-W", "-f=${Package}\\n").stdout.split())
        again = sorted((auto & installed))
        if again:
            inside("apt-mark", "auto", *again)
        return len(wanted)


# ----- what is asked
def install(request):
    bundle = request.get("bundle", "")
    copy = None
    try:
        real = placed(bundle, MAX_SYSTEM_UPDATE)
        store = open_store()
        if _busy(store):
            raise ValueError("an update of the system is under way; try again once it has finished")
        tidy_store(store)                         # what an earlier update left (it would be mistaken for this one's)
        if bundle_kind(real) == "system":
            copy = take_system_bundle(real, store)
            return install_system(bundle, copy)
        if os.path.getsize(real) > MAX_UPDATE:
            raise ValueError("the update file is missing or too large")
        copy = take_bundle(real, store)
        manifest = verify(copy)
    except Exception as error:
        if copy:
            _remove(copy)
        set_status("failed", message="the update was refused: %s" % error)
        return 1
    steps = pending_steps(manifest)
    if manifest.get("os_packages") or steps:
        return install_changing_system(bundle, copy, manifest, steps)
    version, before = manifest["version"], installed_version()
    set_status("installing", version=version, previous=before, previous_release=release_of("current") or "")
    release = os.path.join(APP, "releases", version)
    staging = release + ".new"
    try:
        ensure_layout()
        old = release_of("current")
        for path in (staging, release):
            if os.path.isdir(path) and os.path.realpath(path) != old:
                shutil.rmtree(path)
        os.makedirs(staging)
        unpack(copy, staging)
        install_wheels(staging)
        install_models(staging)
        os.rename(staging, release)
    except Exception as error:
        shutil.rmtree(staging, ignore_errors=True)
        _remove(copy)
        set_status("failed", version=version, message="the update could not be installed: %s" % error)
        return 1
    _remove(copy)
    switch_to(release)
    ok, why = healthy(version)
    if ok:
        if old:
            link(os.path.join(APP, "previous"), os.path.relpath(old, APP))
        prune([release, old])
        _remove(bundle)
        set_status("installed", version=version, previous=before,
                   message="Updated from %s to %s." % (before, version))
        return 0
    if old:
        switch_to(old)
    set_status("rolled back", version=version, previous=before,
               message="Version %s did not start properly (%s), so the device went back to %s." % (version, why, before))
    return 1


def _busy(store):
    state = read_state(store)
    return state is not None and state["STATE"] not in ("", "done", "restored", "failed")


def install_changing_system(bundle, copy, manifest, steps):
    """An ordinary update that also changes the system (operating-system packages, one-off steps): a copy of
    the system first, then the change, then a restart to try it (the start-up system puts the copy back if
    the changed system does not answer, or if the power is cut part-way)."""
    version, before = manifest["version"], installed_version()
    store = system_store()
    old = None
    release = os.path.join(APP, "releases", version)
    staging = release + ".new"
    try:
        if not initramfs_ready():
            # A device made before whole-system updates: the start-up system gets its part first, from this
            # update (a small change, the same one a kernel update makes).
            with tempfile.TemporaryDirectory() as folder:
                payload_files(copy, {"system/companion-system-update", "system/initramfs-hook",
                                     "system/initramfs-premount"}, folder)
                install_startup_files(folder)
            if not initramfs_ready():
                raise ValueError("the start-up system could not be given the part that puts the system back")
        set_status("installing", kind="packages", version=version, previous=before,
                   message="Keeping a copy of the system first (a few minutes).")
        ensure_layout()
        old = release_of("current")
        check_room(store)
        safety_copy(store)
    except Exception as error:
        _remove(copy)
        _remove(os.path.join(store, "previous.tar.xz"))
        set_status("failed", version=version, message="the update could not be installed: %s" % error)
        return 1
    # From here a power cut, or a failure, means the copy goes back at the next start.
    write_info(store, kind="packages", version=version, previous=before, notes=str(manifest.get("notes", ""))[:500],
               previous_release=old or "")
    try:
        set_trigger(store, store_where())
    except Exception as error:
        _remove(copy)
        tidy_store(store)
        set_status("failed", version=version, message="the update could not be started: %s" % error)
        return 1
    write_state(store, STATE="changing", VERSION=version)
    set_status("installing", kind="packages", version=version, previous=before,
               message="Installing the new software and the operating system's packages.")
    try:
        for path in (staging, release):
            if os.path.isdir(path) and os.path.realpath(path) != old:
                shutil.rmtree(path)
        os.makedirs(staging)
        unpack(copy, staging)
        install_wheels(staging)
        install_models(staging)
        run_steps(staging, steps)
        count = install_os_packages(staging)
        os.rename(staging, release)
        switch_to(release, restart=False)
    except Exception as error:
        _remove(copy)
        set_status("installing", kind="packages", version=version, previous=before,
                   message="The update did not install (%s); restarting to put the system back as it was." % error)
        write_info(store, **dict(read_info(store), failure=str(error)[:500]))
        reboot()
        return 1
    _remove(copy)
    _remove(bundle)
    write_state(store, STATE="trial", VERSION=version, ATTEMPTS=0)
    set_status("installing", kind="packages", version=version, previous=before,
               message="Restarting to try the new software%s." % (
                   " and %d operating-system package%s" % (count, "" if count == 1 else "s") if count else ""))
    reboot()
    return 0


def install_system(bundle, copy):
    """A whole-system update: checked, kept in root's store, and put in by the start-up system at the next
    start (which keeps a copy of the system as it is first)."""
    before = installed_version()
    store = system_store()
    try:
        manifest = verify_system(copy)
        if not initramfs_ready():
            # A device whose last update came through an installer from before whole-system updates: its
            # software carries the start-up part, which the start-up system gets now (as a kernel update would).
            current = release_of("current") or os.path.join(APP, "current")
            install_startup_files(os.path.join(current, "system"))
            if not initramfs_ready():
                raise ValueError("this device's start-up system cannot put in a whole system yet: install the latest "
                                 "ordinary update first")
        check_room(store, int(manifest.get("system_unpacked") or 0))
    except Exception as error:
        _remove(copy)
        set_status("failed", kind="system", message="the update was refused: %s" % error)
        return 1
    version = manifest["version"]
    name = "system-%s.update" % re.sub(r"[^0-9A-Za-z.+-]", "", version)
    os.replace(copy, os.path.join(store, name))
    _remove(bundle)
    write_info(store, kind="system", version=version, previous=before, notes=str(manifest.get("notes", ""))[:500],
               kernels=[k for k in manifest.get("kernels") or [] if isinstance(k, str)][:8])
    write_state(store, STATE="staged", VERSION=version, BUNDLE=name, SHA256=manifest["system_sha256"])
    try:
        set_trigger(store, store_where())
    except Exception as error:
        tidy_store(store)
        set_status("failed", kind="system", version=version,
                   message="the update could not be started: %s" % error)
        return 1
    set_status("installing", kind="system", version=version, previous=before,
               message="Restarting to put in the new system. It takes a few minutes and the device restarts "
                       "more than once; leave it plugged in.")
    reboot()
    return 0


def rollback():
    previous, current = release_of("previous"), release_of("current")
    if os.path.isdir(system_store()) and _busy(system_store()):
        set_status("failed", message="an update of the system is under way; try again once it has finished")
        return 1
    if not previous or not os.path.isdir(previous):
        set_status("failed", message="there is no earlier version to go back to")
        return 1
    with open(os.path.join(previous, "core", "companion", "VERSION"), encoding="utf-8") as f:
        version = f.read().strip()
    switch_to(previous)
    ok, why = healthy(version)
    if not ok:
        switch_to(current)
        set_status("failed", message="the earlier version did not start properly (%s); kept this one" % why)
        return 1
    link(os.path.join(APP, "previous"), os.path.relpath(current, APP))
    set_status("installed", version=version, message="Went back to version %s." % version)
    return 0


def _interrupted():
    """Whether an ordinary update was under way when the device stopped (most starts: no)."""
    try:
        with open(os.path.join(UPDATES, "status.json"), encoding="utf-8") as f:
            status = json.load(f)
        return status.get("state") == "installing" and status.get("kind") not in ("system", "packages")
    except (OSError, ValueError, AttributeError):
        return False


def after_boot():
    """At start: an update the power cut short is finished (if the new version answers) or undone."""
    try:
        with open(os.path.join(UPDATES, "status.json"), encoding="utf-8") as f:
            status = json.load(f)
    except (OSError, ValueError):
        return 0
    if status.get("state") != "installing":
        return 0
    version, before = status.get("version", ""), status.get("previous", "")
    old = status.get("previous_release") or ""
    if installed_version() != version:
        set_status("failed", version=version, previous=before,
                   message="The update to %s was cut short (the power went off?), so the device kept %s." % (version, before))
        return 0
    ok, why = healthy(version)
    if ok:
        if old and os.path.isdir(old):
            link(os.path.join(APP, "previous"), os.path.relpath(old, APP))
        prune([release_of("current"), old])
        set_status("installed", version=version, previous=before, message="Updated from %s to %s." % (before, version))
        return 0
    if old and os.path.isdir(old):
        switch_to(old)
    set_status("rolled back", version=version, previous=before,
               message="Version %s did not start properly (%s), so the device went back to %s." % (version, why, before))
    return 1


def system_after_boot():
    """At start: what the start-up system did with an update of the system (whole, or its packages), seen
    through: a new system that answers is confirmed; one that does not is sent back; what was undone or
    refused is reported. Returns None when there is nothing of the kind."""
    store = system_store()
    if not os.path.isdir(store):
        return None
    state = read_state(store)
    if state is None:
        if trigger_in_config():                       # the power went between the two: nothing waits
            clear_trigger(store)
        for name in ("incoming.update", "incoming.update.part", "incoming-system.update",
                     "incoming-system.update.part"):            # an update taken in when the power went
            _remove(os.path.join(store, name))
        return None
    info = read_info(store)
    kind, version = info.get("kind", "system"), state["VERSION"] or info.get("version", "")
    before = info.get("previous", "")
    what = "the whole system" if kind == "system" else "the software and the operating system's packages"
    current = state["STATE"]
    if current in ("staged", "writing", "restoring", "changing"):
        # The start-up system finishes these itself; it did not get to (the trigger was lost), or cannot.
        if not started_with_trigger() and info.get("rearmed") != 1:
            write_info(store, **dict(info, rearmed=1))
            set_trigger(store, store_where())
            set_status("installing", kind=kind, version=version, previous=before,
                       message="Restarting to finish the update.")
            reboot()
            return 0
        clear_trigger(store)
        tidy_store(store)
        set_status("failed", kind=kind, version=version, previous=before,
                   message="The start-up system could not finish the update of %s (%s); the device kept what it "
                           "had." % (what, current))
        return 1
    if current == "trial":
        ok, why = healthy(version)
        if not ok:
            write_state(store, **dict(state, ATTEMPTS=START_TRIES))
            set_status("installing", kind=kind, version=version, previous=before,
                       message="The new system did not start properly (%s); restarting to put the old one back." % why)
            reboot()
            return 1
        write_state(store, **dict(state, STATE="done"))
        current = "done"
    clear_trigger(store)
    if current == "done":
        old = info.get("previous_release") or ""
        if kind == "packages" and old and os.path.isdir(old):
            with system_writable():                   # the system partition is read-only again after a start
                link(os.path.join(APP, "previous"), os.path.relpath(old, APP))
                prune([release_of("current"), old])
        note = ""
        if kind == "system":
            running = os.uname().release
            kernels = info.get("kernels") or []
            try:
                with system_writable():
                    # The start-up system (on the boot partition) made again from the new system, so it carries
                    # the new system's own part of these updates; only for a kernel the new system has.
                    if running in kernels:
                        make_startup_system(running)
                    current_release = release_of("current") or os.path.join(APP, "current")
                    run_steps(current_release, _release_steps(current_release))
            except Exception as error:
                note = " (%s)" % error
            if kernels and running not in kernels:
                note += " The device still starts its own kernel (%s); an ordinary update can bring the new " \
                        "system's." % running
        tidy_store(store)
        set_status("installed", kind=kind, version=version, previous=before,
                   message="Updated %s from %s to %s.%s" % (what, before or "the earlier version", version, note))
        return 0
    if current == "restored":
        failure = info.get("failure")
        tidy_store(store)
        set_status("rolled back", kind=kind, version=version, previous=before,
                   message="The update to %s %s, so the device put its system back as it was (version %s)." % (
                       version, "did not install (%s)" % failure if failure else "did not start properly",
                       installed_version()))
        return 0
    why = _last_log_line(store) or "see the device's log"
    tidy_store(store)
    set_status("failed", kind=kind, version=version, previous=before,
               message="The update of %s to %s was not put in: %s." % (what, version, why))
    return 1


def _release_steps(release):
    """A version's one-off steps not yet run on this device."""
    folder = os.path.join(release or "", "steps")
    if not os.path.isdir(folder):
        return []
    done = steps_done()
    return [name for name in sorted(os.listdir(folder)) if STEP_NAME.match(name) and name not in done]


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def main():
    if sys.argv[1:2] == ["--system-files"]:
        # For the card installers: the list a version's system folder keeps (system/files.json).
        kind = sys.argv[2] if len(sys.argv) > 2 else ""
        if kind not in SWITCHED_ON:
            print("usage: companion-update.py --system-files pi|tvbox", file=sys.stderr)
            return 2
        print(json.dumps({"format": 1, "files": system_files_list(kind)}, indent=1))
        return 0
    if "--boot" in sys.argv[1:]:
        try:
            code = system_after_boot()
        except Exception as error:
            set_status("failed", message="checking an update of the system at start failed: %s" % error)
            code = 1
        if code is not None:
            return code
        if not _interrupted():
            return 0
        with system_writable():
            return after_boot()
    request_path = os.path.join(UPDATES, "request.json")
    taken = request_path + ".taken"
    try:
        os.replace(request_path, taken)          # taken at once, so the request cannot start this twice
    except OSError:
        return 0
    try:
        with open(taken, encoding="utf-8") as f:
            request = json.load(f)
    except (OSError, ValueError):
        request = {}
    finally:
        _remove(taken)
    if request.get("do") == "install":
        with system_writable():
            return install(request)
    if request.get("do") == "rollback":
        with system_writable():
            return rollback()
    set_status("failed", message="an update request that was not understood")
    return 1


if __name__ == "__main__":
    sys.exit(main())
