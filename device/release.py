#!/usr/bin/env python3
"""Make signed software updates for sold devices (docs/32-updates.md). Run on your own computer.

    python3 device/release.py keygen
    python3 device/release.py check
    python3 device/release.py sign companion-2026.12.1.unsigned.update
    python3 device/release.py build --version 2026.12.1 --stage-binary PATH [--notes "What changed"] [--device tvbox]
                                    [--os-packages FOLDER]
    python3 device/release.py build-system --image companion-2026.12.5.img [--device tvbox] [--notes "..."]

keygen makes the key pair updates are signed with, in ~/companion-signing. The private key
(update-key-private.pem) is the one thing that lets anyone update every device you have sold: keep it
off the repository, with a backup somewhere safe (a password manager, an encrypted USB stick). The
public key is copied to device/config/update-key.pem, which goes into every device image and update.
The key files are plain text; you never need to open them.

check says whether your private key matches the public key in this copy of the project (so devices
made from it will accept what you sign), and where devices look for updates.

sign signs an update built without a key: the "Make an update" workflow on GitHub builds one (an
.unsigned.update file), or `build --unsigned` does. It writes `companion-<version>.update` and
`latest.json` beside it (or in --out). Publish both: a new release of your update repository, with the
two files attached.

Each kind of device has its own updates, signed with the same key: the Raspberry Pi device's (product
"companion", published in seafire220/update-repo: device/config/update.json) and a TV box's (product
"companion-tvbox", `build --device tvbox` or the "Make a TV box update" workflow, published in
seafire220/update-repo-tv: tvbox/config/update.json). A TV box update also carries the box's own files
(tvbox/). Each device refuses the other kind's updates; sign says which kind an update is for.

build makes the update here, from this copy of the project, and signs it unless --unsigned is given.
The stage program must be the 64-bit ARM build (stage/README.md); --any-arch skips that check, for
tests only. Every update carries the one-off steps in device/steps/ (each runs once on each device that has
not run it yet), and with --os-packages the operating-system packages in a folder (.deb files, made by
device/os-packages.sh from the image the devices were made from). An update that changes the system like
this keeps a copy of the system first, and goes back to it if the changed system does not start.

build-system makes a whole-system update: the whole system partition of a device image built by
device/build-image.sh (or tvbox/build-image.sh, with --device tvbox), for when something has to change that
an ordinary update cannot reach. Devices put it in at their next start, keeping their own data and settings,
and go back to their old system if the new one does not start. Reading an image needs Linux and root (the
"Make the card image" workflows build one for you, unsigned); --tree takes a folder holding the system
instead. It is signed like any other update (`sign` works on a Mac too).

--key defaults to ~/companion-signing/update-key-private.pem. Nothing here needs OpenSSL: signing is
done in Python (device/ed25519.py), with the same result OpenSSL gives.
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ed25519  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PUBLIC_KEY = os.path.join(REPO, "device", "config", "update-key.pem")
UPDATE_ADDRESS = os.path.join(REPO, "device", "config", "update.json")
DEFAULT_KEY = "~/companion-signing/update-key-private.pem"
# The kinds of device, each with its own updates: what their manifests call them, where their devices look
# (the address a version carries in share/update.json), and the update files' names.
KINDS = {
    "pi": {"product": "companion", "address": UPDATE_ADDRESS, "name": "companion",
           "label": "the Raspberry Pi device"},
    "tvbox": {"product": "companion-tvbox", "address": os.path.join(REPO, "tvbox", "config", "update.json"),
              "name": "companion-tvbox", "label": "TV boxes"},
}
PRODUCT_KIND = {kind["product"]: name for name, kind in KINDS.items()}
# ADDING, MOVING OR REMOVING A SYSTEM FILE? Follow ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md: these lists, the updater's
# (device/updater/companion-update.py), and the card installers must agree. The build refuses otherwise.
# A TV box's own files, carried by its updates as system/tvbox/<name> (the installer knows where each goes).
TVBOX_FILES = {
    "tvbox.conf": "tvbox/config/companion-stage-tvbox.conf",
    "companion-tvbox-sound.service": "tvbox/config/companion-tvbox-sound.service",
    "companion-tvbox-cec.service": "tvbox/config/companion-tvbox-cec.service",
    "companion-tvbox-install.service": "tvbox/config/companion-tvbox-install.service",
    "stage-in-weston": "tvbox/bin/stage-in-weston",
    "companion-tvbox-screen": "tvbox/bin/companion-tvbox-screen",
    "companion-tvbox-sound": "tvbox/bin/companion-tvbox-sound",
    "companion-tvbox-cec": "tvbox/bin/companion-tvbox-cec",
    "companion-tvbox-install": "tvbox/bin/companion-tvbox-install",
    "check-on-box.sh": "tvbox/check-on-box.sh",
}
SYSTEM_FILES = {
    "companion-core.service": "device/systemd/companion-core.service",
    "companion-stage.service": "device/systemd/companion-stage.service",
    "companion-update.service": "device/systemd/companion-update.service",
    "companion-update.path": "device/systemd/companion-update.path",
    "companion-update-boot.service": "device/systemd/companion-update-boot.service",
    "50-companion.rules": "device/config/polkit-companion.rules",
    "companion-update.py": "device/updater/companion-update.py",
    "companion-usb.service": "device/systemd/companion-usb.service",
    "companion-usb-dhcp.service": "device/systemd/companion-usb-dhcp.service",
    "99-companion-backlight.rules": "device/config/99-companion-backlight.rules",
    "companion-usb.nmconnection": "device/config/companion-usb.nmconnection",
    "companion-var-dirs.service": "device/readonly/companion-var-dirs.service",
    "companion-data-check.service": "device/readonly/companion-data-check.service",
    "companion-firstboot.service": "device/readonly/companion-firstboot.service",
    # The start-up system's part of whole-system updates (the device makes its start-up system again with them).
    "companion-system-update": "device/system-update/companion-system-update",
    "initramfs-hook": "device/system-update/initramfs-hook",
    "initramfs-premount": "device/system-update/initramfs-premount",
}
UPDATER = os.path.join(REPO, "device", "updater", "companion-update.py")
INSTRUCTIONS = "ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md"
_updater_module = []


def _updater():
    """The device's updater (device/updater/companion-update.py), whose tables say where each system file goes and
    whose rules say which lists of them a device trusts."""
    if not _updater_module:
        import importlib.util
        spec = importlib.util.spec_from_file_location("companion_update_tables", UPDATER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _updater_module.append(module)
    return _updater_module[0]


def system_files_list(kind):
    """The list a version's system folder keeps (system/files.json): its system files, where each goes, and the
    services switched on, made from the device's updater, which says where each goes. Never edited by hand."""
    return {"format": 1, "files": _updater().system_files_list(kind)}


def check_system_files(kind):
    """Before an update is built: the system files are set up as ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md says. Every
    listed file is there; this tool's lists and the updater's agree; and the version's list is one devices trust.
    ReleaseError, saying what to put right, otherwise."""
    updater = _updater()
    problems = []
    missing = [source for source in list(SYSTEM_FILES.values()) + list(TVBOX_FILES.values()) + list(PROGRAMS)
               if not os.path.isfile(os.path.join(REPO, source))]
    if missing:
        problems.append("listed here but not in the project: %s" % ", ".join(missing))
    own = set(SYSTEM_FILES) - {"companion-update.py", "companion-system-update"}
    places = set(updater.SYSTEM_FILES) | set(updater.STARTUP_FILES)
    for name in sorted(own ^ places):
        problems.append("%s is in %s's SYSTEM_FILES only" % (
            name, "device/release.py" if name in own else "device/updater/companion-update.py"))
    for name in sorted(set(TVBOX_FILES) ^ set(updater.TVBOX_FILES)):
        problems.append("%s is in %s's TVBOX_FILES only" % (
            name, "device/release.py" if name in TVBOX_FILES else "device/updater/companion-update.py"))
    problem = system_files_problem(json.dumps(system_files_list(kind)).encode(), None)
    if problem:
        problems.append(problem)
    if problems:
        raise ReleaseError("the system files are not set up as %s says, so no update was built: %s" % (
            INSTRUCTIONS, "; ".join(problems)))


def system_files_problem(raw, carried):
    """What is wrong, by the device updater's own rules, with an update's list of its system files (system/files.json,
    as bytes), or "" (also with no list: an update made before lists existed). `carried`: the names of the files in
    the update's system folder (None: not looked at)."""
    if raw is None:
        return ""
    updater = _updater()
    try:
        listed = json.loads(raw)
    except ValueError:
        return "its list of system files does not read as JSON"
    if not isinstance(listed, dict) or listed.get("format") != 1 or not isinstance(listed.get("files"), list):
        return "its list of system files is not laid out as one"
    bad = [str(e.get("path") if isinstance(e, dict) else e) for e in listed["files"] if not updater._good_entry(e)]
    if bad:
        return "system files going where devices put none, or with a mode they do not take (SYSTEM_PLACES in the " \
               "updater): %s" % ", ".join(bad)
    if carried is not None:
        absent = [e["source"] for e in listed["files"] if e["source"] not in carried]
        if absent:
            return "system files listed but not carried: %s" % ", ".join(absent)
    units = {updater._unit_of(e["path"]) for e in listed["files"]}
    left_out = sorted(updater.KEPT_SERVICES - units)
    if left_out:
        return "the updater's own services left out of the list: %s" % ", ".join(left_out)
    return ""


# Programs every update carries as bin/<name>, beside the stage program.
PROGRAMS = ("device/usb/companion-usb-gadget", "device/readonly/companion-data-check",
            "device/readonly/companion-firstboot")
STEPS = os.path.join(REPO, "device", "steps")
STEP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.sh$")
MAX_UPDATE = 700 * 1024 * 1024                 # as devices take them (core/companion/updates.py)
MAX_SYSTEM_UPDATE = 2 * 1024 * 1024 * 1024     # one file in a GitHub release
# Left out of a whole-system update: what each device has of its own (kept by the device anyway), what is made
# at each start, and caches.
SYSTEM_EXCLUDES = ("./var/lib/companion/*", "./data/*", "./tmp/*", "./var/tmp/*", "./proc/*", "./sys/*", "./dev/*",
                   "./run/*", "./lost+found", "./boot/firmware/*", "./root/.cache", "./var/cache/apt/archives/*.deb",
                   "./var/lib/apt/lists/*", "./.companion-system-update", "./.companion-keep")
# What a system must have for devices to go on taking updates after they put it in.
SYSTEM_NEEDS = ("opt/companion/updater/companion-update.py", "opt/companion/updater/companion-system-update",
                "etc/initramfs-tools/hooks/companion-system-update",
                "etc/initramfs-tools/scripts/local-premount/companion-system-update")


class ReleaseError(Exception):
    pass


# ----- keys

def keygen(folder="~/companion-signing", public_key=PUBLIC_KEY):
    folder = os.path.expanduser(folder)
    private = os.path.join(folder, "update-key-private.pem")
    if os.path.exists(private):
        raise ReleaseError("%s already exists; a new key would lock out every device made with the old one" % private)
    os.makedirs(folder, exist_ok=True)
    os.chmod(folder, 0o700)
    data = ed25519.new_private_key()
    fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    public = ed25519.public_pem(ed25519.public_key(ed25519.read_private_key(data)))
    with open(os.path.join(folder, "update-key.pem"), "wb") as f:
        f.write(public)
    os.makedirs(os.path.dirname(public_key), exist_ok=True)
    with open(public_key, "wb") as f:
        f.write(public)
    print("Private key: %s  (keep it secret, back it up, never commit it)" % private)
    print("Public key:  %s  (commit this; every image and update carries it)" % public_key)
    return private


def read_key(path):
    """The private key in `path` (32 bytes). Raises ReleaseError saying what is wrong."""
    path = os.path.expanduser(path)
    try:
        with open(path, "rb") as f:
            return ed25519.read_private_key(f.read())
    except FileNotFoundError:
        raise ReleaseError("there is no private key at %s (give its place with --key)" % path)
    except OSError as error:
        raise ReleaseError("the private key at %s cannot be read (%s)" % (path, error))
    except ValueError as error:
        raise ReleaseError("%s: %s" % (path, error))


def read_public(path=PUBLIC_KEY):
    try:
        with open(path, "rb") as f:
            return ed25519.read_public_key(f.read())
    except FileNotFoundError:
        raise ReleaseError("there is no public key at %s: run `release.py keygen` first" % path)
    except ValueError as error:
        raise ReleaseError("%s: %s" % (path, error))


def update_address(path=UPDATE_ADDRESS):
    try:
        with open(path, encoding="utf-8") as f:
            return str(json.load(f).get("url") or "").strip()
    except (OSError, ValueError, AttributeError):
        return ""


def check(key=DEFAULT_KEY, public_key=PUBLIC_KEY):
    """Say whether the private key matches the project's public key. Returns True if it does."""
    seed = read_key(key)
    mine = ed25519.public_key(seed)
    project = read_public(public_key)
    if not ed25519.verify(mine, b"check", ed25519.sign(seed, b"check")):
        raise ReleaseError("the private key does not sign correctly")
    print("Your private key:     %s  (fingerprint %s)" % (os.path.expanduser(key), ed25519.fingerprint(mine)))
    print("The project's public key: %s  (fingerprint %s)" % (os.path.relpath(public_key, REPO), ed25519.fingerprint(project)))
    if mine != project:
        print("They do NOT match: devices made from this project would refuse updates signed with this key.")
        return False
    print("They match: devices made from this project accept updates you sign with this key.")
    for kind in KINDS.values():
        address = update_address(kind["address"])
        print("Updates for %s are looked for at: %s" % (
            kind["label"], address or "(nowhere: %s has no url)" % os.path.relpath(kind["address"], REPO)))
    return True


# ----- making an update

def _add(tar, name, data, mode=0o644):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = int(time.time())
    tar.addfile(info, io.BytesIO(data))


def _add_tree(tar, source, prefix, skip=("__pycache__", "tests")):
    for root, dirs, files in os.walk(source):
        dirs[:] = sorted(d for d in dirs if d not in skip and not d.startswith("."))
        for name in sorted(files):
            if name.endswith((".pyc", ".pyo")) or name.startswith("."):
                continue
            path = os.path.join(root, name)
            if os.path.islink(path):
                continue
            rel = os.path.relpath(path, source).replace(os.sep, "/")
            with open(path, "rb") as f:
                data = f.read()
            _add(tar, "%s/%s" % (prefix, rel), data, 0o755 if os.access(path, os.X_OK) else 0o644)


def _is_arm64(path):
    with open(path, "rb") as f:
        head = f.read(20)
    return head[:4] == b"\x7fELF" and head[4] == 2 and int.from_bytes(head[18:20], "little") == 183


def _commit():
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"]
    try:
        done = subprocess.run(["git", "-C", REPO, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10)
        return done.stdout.strip() if done.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def steps(folder=None):
    """The one-off steps every update carries (device/steps/*.sh), by name."""
    folder = folder or STEPS
    if not os.path.isdir(folder):
        return []
    found = sorted(name for name in os.listdir(folder) if name.endswith(".sh"))
    for name in found:
        if not STEP_NAME.match(name):
            raise ReleaseError("a step's name is letters, digits, dots, dashes and underscores, ending .sh: %s" % name)
    return found


def os_packages(folder):
    """The operating-system packages in `folder` (.deb files for 64-bit ARM, or for any machine), by file name."""
    if not folder:
        return []
    if not os.path.isdir(folder):
        raise ReleaseError("there is no folder of packages at %s" % folder)
    debs = sorted(name for name in os.listdir(folder) if name.endswith(".deb"))
    if not debs:
        raise ReleaseError("%s holds no .deb packages" % folder)
    for name in debs:
        arch = name[:-len(".deb")].rsplit("_", 1)[-1]
        if "_" not in name or arch not in ("arm64", "all"):
            raise ReleaseError("%s is not a package for the devices (its name should end _arm64.deb or _all.deb, as apt "
                               "names them)" % name)
    return debs


def _payload(version, stage_binary, requirements=None, wheels=None, models=None, public_key=PUBLIC_KEY, kind="pi",
             packages=None, packages_folder=None):
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w:gz") as tar:
        _add_tree(tar, os.path.join(REPO, "core"), "core")
        _add(tar, "core/companion/VERSION", (version + "\n").encode())
        with open(stage_binary, "rb") as f:
            _add(tar, "bin/stage", f.read(), 0o755)
        for program in PROGRAMS:
            with open(os.path.join(REPO, program), "rb") as f:
                _add(tar, "bin/" + os.path.basename(program), f.read(), 0o755)
        vrma = os.path.join(REPO, "stage", "motions", "vrma")
        for name in sorted(os.listdir(vrma)):
            if name.endswith(".vrma"):
                with open(os.path.join(vrma, name), "rb") as f:
                    _add(tar, "share/vrma/" + name, f.read())
        with open(public_key, "rb") as f:
            _add(tar, "share/update-key.pem", f.read())
        with open(KINDS[kind]["address"], "rb") as f:
            _add(tar, "share/update.json", f.read())
        third_party = os.path.join(REPO, "THIRD_PARTY.md")
        if os.path.isfile(third_party):
            with open(third_party, "rb") as f:
                _add(tar, "share/THIRD_PARTY.md", f.read())
        with open(os.path.join(REPO, "stage", "THIRD_PARTY_LICENSES.txt"), "rb") as f:
            _add(tar, "share/licenses/stage.txt", f.read())
        for name, source in SYSTEM_FILES.items():
            with open(os.path.join(REPO, source), "rb") as f:
                _add(tar, "system/" + name, f.read(), 0o755 if os.access(os.path.join(REPO, source), os.X_OK) or
                     name.endswith(".py") else 0o644)
        if kind == "tvbox":
            for name, source in TVBOX_FILES.items():
                with open(os.path.join(REPO, source), "rb") as f:
                    _add(tar, "system/tvbox/" + name, f.read(), 0o644 if "." in name and not name.endswith(".sh") else 0o755)
        # The version's own list of its system files, so a device puts exactly these in place, and takes away the
        # ones the version before had and this one does not (device/updater/companion-update.py).
        _add(tar, "system/files.json", (json.dumps(system_files_list(kind), indent=1) + "\n").encode())
        for name in steps():
            with open(os.path.join(STEPS, name), "rb") as f:
                _add(tar, "steps/" + name, f.read(), 0o755)
        for name in packages or []:
            with open(os.path.join(packages_folder, name), "rb") as f:
                _add(tar, "os/" + name, f.read())
        if requirements:
            with open(requirements, "rb") as f:
                _add(tar, "requirements.txt", f.read())
            _add_tree(tar, wheels, "wheels", skip=())
        if models:
            _add_tree(tar, models, "models", skip=())
    return payload.getvalue()


def _write_update(path, manifest_bytes, member, source, signature=None):
    """An update file: its description, its signature (if signed) and its contents (`member`), from bytes, a
    file's path, or an open file and its size (copied as it is read, so a large one never sits in memory)."""
    with tarfile.open(path + ".part", "w:") as tar:
        _add(tar, "manifest.json", manifest_bytes)
        if signature is not None:
            _add(tar, "manifest.sig", signature)
        if isinstance(source, bytes):
            _add(tar, member, source)
        else:
            info = tarfile.TarInfo(member)
            info.mode = 0o644
            info.mtime = int(time.time())
            if isinstance(source, str):
                info.size = os.path.getsize(source)
                with open(source, "rb") as f:
                    tar.addfile(info, f)
            else:
                handle, info.size = source
                tar.addfile(info, handle)
    os.replace(path + ".part", path)


def _file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _latest(path, version, notes, kind=None):
    latest = {"version": version, "url": os.path.basename(path), "sha256": _file_sha256(path),
              "size": os.path.getsize(path), "notes": notes}
    if kind == "system":
        latest["kind"] = "system"
    with open(os.path.join(os.path.dirname(path), "latest.json"), "w", encoding="utf-8") as f:
        json.dump(latest, f, indent=1)


def _check_version(version):
    if not version or not all(p.isdigit() for p in version.split(".")):
        raise ReleaseError("a version is numbers with dots, such as 2026.12.1")


def _signing_seed(key, project):
    seed = read_key(key or DEFAULT_KEY)
    if ed25519.public_key(seed) != project:
        raise ReleaseError("the private key does not match device/config/update-key.pem: devices would refuse "
                           "this update")
    return seed


def build(version, stage_binary, key=None, out="dist", notes="", min_version="", requirements=None, wheels=None,
          models=None, any_arch=False, public_key=PUBLIC_KEY, unsigned=False, kind="pi", packages_folder=None):
    """Write OUT/companion-<version>.update and OUT/latest.json (or, unsigned, OUT/companion-<version>.unsigned.update,
    to sign with `sign`); for TV boxes (kind "tvbox"), companion-tvbox-<version>.... Returns the update's path."""
    if kind not in KINDS:
        raise ReleaseError("the kind of device is pi or tvbox, not %s" % kind)
    check_system_files(kind)
    product, name = KINDS[kind]["product"], KINDS[kind]["name"]
    project = read_public(public_key)
    seed = None if unsigned else _signing_seed(key, project)
    if not update_address(KINDS[kind]["address"]):
        raise ReleaseError("%s has no update address: devices given this update would stop looking for updates"
                           % os.path.relpath(KINDS[kind]["address"], REPO))
    if not os.path.isfile(stage_binary) or (not any_arch and not _is_arm64(stage_binary)):
        raise ReleaseError("the stage program must be the 64-bit ARM build (stage/README.md)")
    _check_version(version)
    packages = os_packages(packages_folder)
    payload_bytes = _payload(version, stage_binary, requirements, wheels, models, public_key, kind, packages,
                             packages_folder)
    if len(payload_bytes) > MAX_UPDATE - 64 * 1024:
        raise ReleaseError("the update would be %d MB; devices take at most %d MB in one" % (
            len(payload_bytes) // 1000000, MAX_UPDATE // 1000000))
    manifest = {"format": 1, "product": product, "version": version, "min_version": min_version or "",
                "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "notes": notes,
                "payload_sha256": hashlib.sha256(payload_bytes).hexdigest(), "payload_size": len(payload_bytes),
                "steps": steps(), "os_packages": packages}
    commit = _commit()
    if commit:
        manifest["commit"] = commit
    manifest_bytes = json.dumps(manifest, indent=1).encode()
    os.makedirs(out, exist_ok=True)
    if unsigned:
        path = os.path.join(out, "%s-%s.unsigned.update" % (name, version))
        _write_update(path, manifest_bytes, "payload.tar.gz", payload_bytes)
        print("Made %s (%.1f MB). Sign it with: python3 device/release.py sign %s" % (
            os.path.basename(path), os.path.getsize(path) / 1e6, os.path.basename(path)))
        return path
    path = os.path.join(out, "%s-%s.update" % (name, version))
    _write_update(path, manifest_bytes, "payload.tar.gz", payload_bytes, ed25519.sign(seed, manifest_bytes))
    _latest(path, version, notes)
    print("Made %s (%.1f MB) and latest.json in %s, for %s%s" % (
        os.path.basename(path), os.path.getsize(path) / 1e6, out, KINDS[kind]["label"],
        " (with %d operating-system packages)" % len(packages) if packages else ""))
    return path


# ----- whole-system updates

def _run(*args, **kw):
    done = subprocess.run(list(args), capture_output=True, text=True, **kw)
    if done.returncode != 0:
        raise ReleaseError("%s failed: %s" % (args[0], (done.stderr or done.stdout).strip()[-300:]))
    return done.stdout


@contextlib.contextmanager
def _system_of(image=None, tree=None, work=None):
    """The system partition of a device image (mounted, read-only), or a folder holding one."""
    if tree:
        if not os.path.isdir(tree):
            raise ReleaseError("there is no folder at %s" % tree)
        yield tree
        return
    if not image or not os.path.isfile(image):
        raise ReleaseError("there is no image at %s" % image)
    if sys.platform != "linux" or os.geteuid() != 0:
        raise ReleaseError("reading an image needs Linux and root (sudo); the image workflows build a whole-system "
                           "update for you")
    with tempfile.TemporaryDirectory(dir=work) as folder:
        raw = image
        if image.endswith(".xz"):
            raw = os.path.join(folder, "image.img")
            with open(raw, "wb") as f:
                subprocess.run(["xz", "-dc", image], stdout=f, check=True)
        table = json.loads(_run("sfdisk", "-J", raw))["partitiontable"]["partitions"]
        if len(table) < 2:
            raise ReleaseError("%s has no system partition" % image)
        start, size = table[1]["start"] * 512, table[1]["size"] * 512
        loop = _run("losetup", "-r", "-f", "--show", "-o", str(start), "--sizelimit", str(size), raw).strip()
        point = os.path.join(folder, "system")
        os.makedirs(point)
        try:
            _run("mount", "-o", "ro", loop, point)
            try:
                yield point
            finally:
                subprocess.run(["umount", point])
        finally:
            subprocess.run(["losetup", "-d", loop])


def _check_system(root, version, kind, public):
    """The version of the device software in a system, after checking devices can go on with it: it is for
    this kind of device, carries the same key and an update address, can take later whole-system updates, and
    is no maker's test card or installer card."""
    app = os.path.join(root, "opt", "companion")
    try:
        current = os.readlink(os.path.join(app, "current"))
    except OSError:
        raise ReleaseError("this system has no device software in it (no /opt/companion/current)")
    release = os.path.normpath(os.path.join(app, current))
    if not release.startswith(app + os.sep):
        raise ReleaseError("this system's /opt/companion/current points outside it")
    try:
        with open(os.path.join(release, "core", "companion", "VERSION"), encoding="utf-8") as f:
            found = f.read().strip()
        with open(os.path.join(release, "share", "update.json"), encoding="utf-8") as f:
            where = json.load(f)
        with open(os.path.join(release, "share", "update-key.pem"), "rb") as f:
            carried = ed25519.read_public_key(f.read())
    except (OSError, ValueError) as error:
        raise ReleaseError("this system's device software is incomplete (%s)" % error)
    if version and version != found:
        raise ReleaseError("this system holds version %s of the device software, not %s" % (found, version))
    _check_version(found)
    if (where.get("product") or "companion") != KINDS[kind]["product"]:
        raise ReleaseError("this system is for %s, not %s" % (
            KINDS[PRODUCT_KIND.get(where.get("product") or "companion", "pi")]["label"], KINDS[kind]["label"]))
    if not str(where.get("url") or "").strip():
        raise ReleaseError("this system has no update address: devices that put it in would stop looking for updates")
    if carried != public:
        raise ReleaseError("this system carries a different update key (fingerprint %s) from yours (%s): devices that "
                           "put it in would refuse your later updates" % (
                               ed25519.fingerprint(carried), ed25519.fingerprint(public)))
    for need in SYSTEM_NEEDS:
        if not os.path.isfile(os.path.join(root, need)):
            raise ReleaseError("this system lacks /%s: devices that put it in could not take later whole-system "
                               "updates (build the image again with this project)" % need)
    if os.path.exists(os.path.join(root, "etc", "companion", "installer")):
        raise ReleaseError("this is an installer card's image; make whole-system updates from an ordinary image")
    if os.path.exists(os.path.join(root, "root", ".ssh", "authorized_keys")):
        raise ReleaseError("this image lets someone log in over SSH (a maker's test image); make whole-system "
                           "updates from an ordinary image")
    return found


def _tree_bytes(root):
    total = 0
    skip = tuple(os.path.join(root, e[2:].rstrip("/*")) for e in SYSTEM_EXCLUDES)
    for folder, dirs, files in os.walk(root):
        if folder != root and folder.startswith(skip):
            dirs[:] = []
            continue
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


def _system_tar(root, out):
    """The system's files (as GNU tar keeps them: numeric owners, permissions, capabilities, ACLs), compressed
    with xz, into `out`. Returns its SHA-256 and size."""
    version = subprocess.run(["tar", "--version"], capture_output=True, text=True).stdout
    if "GNU tar" not in version:
        raise ReleaseError("making a whole-system update needs GNU tar (on a Mac: brew install gnu-tar, as tar)")
    args = ["tar", "--numeric-owner", "--xattrs", "--xattrs-include=*", "--acls", "-C", root, "-cf", "-"]
    args += ["--exclude=%s" % e for e in SYSTEM_EXCLUDES] + ["."]
    tar = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    xz = subprocess.Popen(["xz", "-6", "-T0", "-c"], stdin=tar.stdout, stdout=subprocess.PIPE)
    tar.stdout.close()
    digest, size = hashlib.sha256(), 0
    with open(out, "wb") as f:
        for chunk in iter(lambda: xz.stdout.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
            f.write(chunk)
    xz.wait()
    problems = tar.stderr.read().decode("utf-8", "replace")
    tar.wait()
    if tar.returncode != 0 or xz.returncode != 0:
        raise ReleaseError("the system could not be packed: %s" % problems.strip()[-300:])
    return digest.hexdigest(), size


def build_system(image=None, tree=None, version=None, key=None, out="dist", notes="", min_version="", unsigned=False,
                 kind="pi", public_key=PUBLIC_KEY, work=None):
    """Write OUT/<name>-<version>-system.update (and latest.json), or unsigned OUT/<name>-<version>-system.unsigned.update:
    a whole-system update made from a device image's system partition (or a folder holding one). Returns its path."""
    if kind not in KINDS:
        raise ReleaseError("the kind of device is pi or tvbox, not %s" % kind)
    product, name = KINDS[kind]["product"], KINDS[kind]["name"]
    project = read_public(public_key)
    seed = None if unsigned else _signing_seed(key, project)
    os.makedirs(out, exist_ok=True)
    packed = os.path.join(out, ".system.tar.xz.part")
    try:
        with _system_of(image, tree, work) as root:
            version = _check_system(root, version, kind, project)
            modules = os.path.join(root, "usr", "lib", "modules")
            kernels = sorted(os.listdir(modules)) if os.path.isdir(modules) else []
            unpacked = _tree_bytes(root)
            print("Packing the system of %s (version %s, %.1f GB; kernels %s); this takes a while" % (
                image or tree, version, unpacked / 1e9, ", ".join(kernels) or "none"))
            digest, size = _system_tar(root, packed)
        if size > MAX_SYSTEM_UPDATE - 1024 * 1024:
            raise ReleaseError("the whole-system update would be %.2f GB; a GitHub release takes at most 2 GB in one "
                               "file" % (size / 1e9))
        manifest = {"format": 1, "kind": "system", "product": product, "version": version,
                    "min_version": min_version or "", "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "notes": notes, "system_sha256": digest, "system_size": size, "system_unpacked": unpacked,
                    "kernels": kernels}
        commit = _commit()
        if commit:
            manifest["commit"] = commit
        manifest_bytes = json.dumps(manifest, indent=1).encode()
        if unsigned:
            path = os.path.join(out, "%s-%s-system.unsigned.update" % (name, version))
            _write_update(path, manifest_bytes, "system.tar.xz", packed)
            print("Made %s (%.0f MB). Sign it with: python3 device/release.py sign %s" % (
                os.path.basename(path), os.path.getsize(path) / 1e6, os.path.basename(path)))
            return path
        path = os.path.join(out, "%s-%s-system.update" % (name, version))
        _write_update(path, manifest_bytes, "system.tar.xz", packed, ed25519.sign(seed, manifest_bytes))
        _latest(path, version, notes, kind="system")
        print("Made %s (%.0f MB) and latest.json in %s, for %s" % (
            os.path.basename(path), os.path.getsize(path) / 1e6, out, KINDS[kind]["label"]))
        return path
    finally:
        if os.path.exists(packed):
            os.remove(packed)


# ----- signing

def _carried_by_payload(handle):
    """What an ordinary update's payload carries for later updates: (key bytes, update.json, file count, its list of
    system files as bytes (None without one), the names of the files in its system folder)."""
    with tarfile.open(fileobj=handle, mode="r|gz") as payload:
        key, where, files, listed, system = None, None, 0, None, set()
        for member in payload:
            files += 1
            if member.name == "share/update-key.pem":
                key = payload.extractfile(member).read()
            elif member.name == "share/update.json":
                where = json.loads(payload.extractfile(member).read())
            elif member.name == "system/files.json":
                listed = payload.extractfile(member).read()
            elif member.name.startswith("system/") and member.isfile():
                system.add(member.name[len("system/"):])
    return key, where, files, listed, system


def _carried_by_system(handle):
    """What a whole system carries for later updates, read as it streams past: (key bytes, update.json, file count,
    kernels, problems)."""
    links, found, files, kernels, problems = {}, {}, 0, set(), []
    with tarfile.open(fileobj=handle, mode="r|xz") as system:
        for member in system:
            name = member.name[2:] if member.name.startswith("./") else member.name
            files += 1
            if name == "opt/companion/current" and member.issym():
                links[name] = member.linkname
            elif re.fullmatch(r"opt/companion/releases/[^/]+/share/(update-key\.pem|update\.json)", name) and member.isfile():
                found[name] = system.extractfile(member).read()
            elif re.fullmatch(r"usr/lib/modules/[^/]+", name) and member.isdir():
                kernels.add(name.rsplit("/", 1)[1])
            elif name in ("etc/companion/installer", "root/.ssh/authorized_keys"):
                problems.append(name)
            elif name in SYSTEM_NEEDS:
                found[name] = b""
    current = links.get("opt/companion/current", "")
    release = os.path.normpath(os.path.join("opt/companion", current)) if current else ""
    key = found.get(release + "/share/update-key.pem")
    where = found.get(release + "/share/update.json")
    problems += ["no /%s" % need for need in SYSTEM_NEEDS if need not in found]
    return key, json.loads(where) if where else None, files, sorted(kernels), problems


def sign(unsigned_path, key=DEFAULT_KEY, out=None, public_key=PUBLIC_KEY, notes=None):
    """Sign an update built without a key, ordinary or whole-system. Checks it first: its contents match its
    description, and it carries your public key and an update address (or devices would be locked out after
    installing it). Large updates are read as they stream, never all at once. `notes` (what buyers see on the
    settings page) replaces the ones it was built with. Returns the signed update's path."""
    return _sign(unsigned_path, key, out, public_key, notes)["path"]


def _sign(unsigned_path, key=DEFAULT_KEY, out=None, public_key=PUBLIC_KEY, notes=None, advice=True, say=print):
    """sign(), saying what was signed: {"path", "latest", "version", "notes", "system", "label", "repository",
    "kind"} ("pi" or "tvbox"). What it tells you goes to `say` (one line at a time)."""
    seed = read_key(key)
    public = ed25519.public_key(seed)
    try:
        archive = tarfile.open(unsigned_path, "r:")
    except (OSError, tarfile.TarError):
        raise ReleaseError("%s is not an update file" % unsigned_path)
    with archive:
        names = {m.name: m for m in archive.getmembers()}
        system = "system.tar.xz" in names
        member = "system.tar.xz" if system else "payload.tar.gz"
        if set(names) - {"manifest.json", "manifest.sig", member} or "manifest.json" not in names or \
                member not in names:
            raise ReleaseError("%s is not laid out as an update" % unsigned_path)
        manifest_bytes = archive.extractfile(names["manifest.json"]).read()
        try:
            manifest = json.loads(manifest_bytes)
        except ValueError:
            raise ReleaseError("the update's description cannot be read")
        if not isinstance(manifest, dict) or manifest.get("product") not in PRODUCT_KIND or manifest.get("format") != 1:
            raise ReleaseError("this is not an update for the character device")
        if (manifest.get("kind") == "system") != system:
            raise ReleaseError("the update is not laid out as its description says")
        if notes is not None:
            manifest["notes"] = notes
            manifest_bytes = json.dumps(manifest, indent=1).encode()
        kind = KINDS[PRODUCT_KIND[manifest["product"]]]
        digest = hashlib.sha256()
        handle = archive.extractfile(names[member])
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
        if digest.hexdigest() != manifest.get("system_sha256" if system else "payload_sha256"):
            raise ReleaseError("the update's contents do not match its description; it was not signed")
        kernels, problems = [], []
        listed, in_system = None, None
        try:
            if system:
                say("Reading the whole system to check it (a minute or two)...")
                carried_key, carried, files, kernels, problems = _carried_by_system(archive.extractfile(names[member]))
            else:
                carried_key, carried, files, listed, in_system = _carried_by_payload(archive.extractfile(names[member]))
            if carried_key is None or not isinstance(carried, dict):
                raise KeyError("share/update-key.pem")
            carried_address = carried.get("url", "")
            carried_product = carried.get("product") or "companion"
        except (KeyError, AttributeError, ValueError, tarfile.TarError, EOFError, OSError):
            raise ReleaseError("the update does not carry an update key and address; it was not signed")
        if problems:
            raise ReleaseError("the system in this update is not one to send to devices (%s); it was not signed" %
                               ", ".join(problems))
        try:
            carried = ed25519.read_public_key(carried_key)
        except ValueError:
            raise ReleaseError("the update carries a broken update key; it was not signed")
        if carried != public:
            raise ReleaseError("the update carries a different public key (fingerprint %s) from yours (%s): devices that "
                               "installed it would refuse your later updates. It was not signed." % (
                                   ed25519.fingerprint(carried), ed25519.fingerprint(public)))
        if not str(carried_address).strip():
            raise ReleaseError("the update has no update address: devices that installed it would stop looking for "
                               "updates. It was not signed.")
        if carried_product != manifest["product"]:
            raise ReleaseError("the update is for %s, but devices that installed it would then look for %s updates: it "
                               "was not signed." % (kind["label"], KINDS[PRODUCT_KIND.get(carried_product, "pi")]["label"]))
        if not system:
            wrong = system_files_problem(listed, in_system)
            if wrong:
                raise ReleaseError("the update's system files are not right (%s): devices would take none of theirs "
                                   "away. It was not signed. %s says how system files are listed." % (wrong, INSTRUCTIONS))
            if listed is None:
                say("Note: this update does not list its system files (made before 2026-12-05?): devices put them in "
                    "place, but take none away.")
        if os.path.isfile(public_key) and read_public(public_key) != public:
            say("Note: this copy of the project has a different public key; the update itself carries yours.")
        version = str(manifest.get("version", ""))
        size = names[member].size
        say("For:      %s%s" % (kind["label"], " (a whole-system update)" if system else ""))
        say("Version:  %s" % version)
        say("Notes:    %s" % (manifest.get("notes") or "(none)"))
        built = (" from commit " + manifest["commit"][:12]) if manifest.get("commit") else ""
        say("Built:    %s%s" % (manifest.get("created", "?"), built))
        say("Contents: %d files, %.1f MB" % (files, size / 1e6))
        if system:
            say("Kernels:  %s (a device keeps the kernel it starts with)" % (", ".join(kernels) or "none"))
        if manifest.get("os_packages"):
            say("Packages: %d operating-system packages" % len(manifest["os_packages"]))
        if manifest.get("steps"):
            say("Steps:    %s" % ", ".join(manifest["steps"]))
        say("Devices will next look for updates at: %s" % carried_address)
        out = out or os.path.dirname(os.path.abspath(unsigned_path))
        os.makedirs(out, exist_ok=True)
        path = os.path.join(out, "%s-%s%s.update" % (kind["name"], version, "-system" if system else ""))
        _write_update(path, manifest_bytes, member, (archive.extractfile(names[member]), size),
                      ed25519.sign(seed, manifest_bytes))
    _latest(path, version, str(manifest.get("notes") or ""), kind="system" if system else None)
    say("Signed: %s and latest.json in %s" % (os.path.basename(path), out))
    if advice:
        say("Publish both as a new release of %s (docs/32-updates.md), or let `release.py publish` do it next time."
              % _repository(carried_address))
    return {"path": path, "latest": os.path.join(out, "latest.json"), "version": version,
            "notes": str(manifest.get("notes") or ""), "system": system, "label": kind["label"],
            "kind": PRODUCT_KIND[manifest["product"]],
            "repository": _repository(carried_address) if _is_github(carried_address) else ""}


def _is_github(url):
    parts = str(url).split("/")
    return len(parts) > 4 and parts[2] == "github.com"


def _repository(url):
    """The GitHub repository an update address is in ("seafire220/update-repo-tv"), or the address itself."""
    parts = str(url).split("/")
    if len(parts) > 4 and parts[2] == "github.com":
        return parts[3] + "/" + parts[4]
    return "your update repository (%s)" % url


# ----- publishing (on your own computer, with GitHub's command-line tool)

def _gh():
    """GitHub's command-line tool, `gh` (COMPANION_GH stands in for it in tests)."""
    return shlex.split(os.environ.get("COMPANION_GH", "gh"))


def _gh_run(args, capture=True):
    try:
        done = subprocess.run(_gh() + list(args), capture_output=capture, text=True, timeout=3600)
    except FileNotFoundError:
        raise ReleaseError("publishing needs GitHub's command-line tool: install it (on a Mac: brew install gh), then "
                           "sign in once with: gh auth login")
    if done.returncode != 0:
        raise ReleaseError("gh %s failed: %s" % (" ".join(args[:2]), ((done.stderr or "") if capture else "").strip()[-400:]))
    return done.stdout if capture else ""


def _project_repository():
    """owner/name of this project on GitHub, from its git remote."""
    try:
        url = subprocess.run(["git", "-C", REPO, "remote", "get-url", "origin"], capture_output=True, text=True,
                             timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        url = ""
    found = re.search(r"github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    return "%s/%s" % found.groups() if found else ""


def _run_of(source):
    """(owner/name, run id) from a workflow run's link, or a run id of this project."""
    found = re.search(r"github\.com/([^/]+)/([^/]+)/actions/runs/(\d+)", source)
    if found:
        return "%s/%s" % found.group(1, 2), found.group(3)
    if source.isdigit():
        repository = _project_repository()
        if not repository:
            raise ReleaseError("give the run's whole link (https://github.com/.../actions/runs/...)")
        return repository, source
    raise ReleaseError("%s is neither an update file nor a workflow run's link" % source)


def _download_unsigned(repository, run, folder, artifact=None, say=print):
    """The unsigned update a workflow run made, downloaded into `folder`. Returns its path."""
    if not artifact:
        names = _gh_run(["api", "repos/%s/actions/runs/%s/artifacts" % (repository, run), "--jq",
                         ".artifacts[] | select(.expired | not) | .name"]).split()
        found = [name for name in names if name.endswith("-unsigned")]
        if not found:
            raise ReleaseError("run %s has no unsigned update (is it a finished 'Make an update' run, or an image run "
                               "with system_update ticked? Artifacts are kept 30 days)" % run)
        if len(found) > 1:
            raise ReleaseError("run %s has several updates (%s): choose one with --artifact" % (run, ", ".join(found)))
        artifact = found[0]
    say("Downloading %s from run %s..." % (artifact, run))
    _gh_run(["run", "download", str(run), "--repo", repository, "--name", artifact, "--dir", folder])
    updates = [os.path.join(folder, name) for name in sorted(os.listdir(folder)) if name.endswith(".unsigned.update")]
    if len(updates) != 1:
        raise ReleaseError("the artifact %s does not hold one unsigned update" % artifact)
    return updates[0]


def prepare_release(source, key=DEFAULT_KEY, notes=None, out=None, artifact=None, public_key=PUBLIC_KEY, work=None,
                    say=print):
    """The first half of publishing: the update a workflow run built downloaded into `work` (or an unsigned
    update file taken as it is), checked, and signed with your key; its two files kept in OUT (default
    dist/published)/<update repository>-v<version>. Returns _sign's description with "tag", "folder" and
    "files" (the signed update, then latest.json) added."""
    unsigned = source if os.path.isfile(source) else _download_unsigned(*_run_of(source), work, artifact, say=say)
    signed_folder = out or os.path.join(REPO, "dist", "published")
    info = _sign(unsigned, key, out=os.path.join(signed_folder, "pending"), public_key=public_key, notes=notes,
                 advice=False, say=say)
    if not info["repository"]:
        raise ReleaseError("the update's address is not a GitHub release: publish the two files there yourself")
    tag = "v" + info["version"]
    final = os.path.join(signed_folder, "%s-%s" % (info["repository"].replace("/", "-"), tag))
    if os.path.isdir(final):
        shutil.rmtree(final)
    os.replace(os.path.join(signed_folder, "pending"), final)
    info["files"] = [os.path.join(final, os.path.basename(info["path"])), os.path.join(final, "latest.json")]
    info.update(tag=tag, folder=final, path=info["files"][0], latest=info["files"][1])
    return info


TEST_BUILD = re.compile(r" \(test build from ([A-Za-z0-9._/-]+)\)$")


def create_release(info, draft=False, test_from=None):
    """The second half: a release of the update repository its kind of device looks in, holding the two signed
    files: the latest release, which devices find, or a draft, which they do not see. `test_from` (a branch other
    than main) makes it a test build: a draft only, marked as one in its title, for trying on your own device.
    Returns its address."""
    title = "%s%s" % (info["version"], " (whole system)" if info["system"] else "")
    body = (info["notes"] or "Fixes and improvements.") + "\n\nFor %s. Signed with the maker's key; devices check " \
        "the signature themselves." % info["label"]
    if test_from:
        if not draft:
            raise ReleaseError("a test build from a branch can only be a draft: merge the branch into main, then "
                               "build from main to release it")
        title += " (test build from %s)" % test_from
        body = ("A test build from the branch %s, for trying on your own device before the branch is merged. Not for "
                "the devices: the release desk will not publish it.\n\n" % test_from) + body
    out = _gh_run(["release", "create", info["tag"], "--repo", info["repository"], "--title", title, "--notes", body] +
                  (["--draft"] if draft else ["--latest"]) + info["files"])
    found = re.search(r"https://github\.com/\S+", out or "")
    return found.group(0) if found else "https://github.com/%s/releases/tag/%s" % (info["repository"], info["tag"])


def publish(source, key=DEFAULT_KEY, notes=None, draft=False, yes=False, out=None, artifact=None,
            public_key=PUBLIC_KEY, answer=None):
    """Make an update reach the devices, from your own computer: download what a workflow run built (or take an
    unsigned update file), check and sign it with your key, and put it on a release of the update repository
    its kind of device looks in (or a draft, which devices do not see). Returns the release's tag."""
    _gh_run(["auth", "status"])
    folder = tempfile.mkdtemp(prefix="companion-publish-")
    try:
        info = prepare_release(source, key, notes, out, artifact, public_key, work=folder)
        tag = info["tag"]
        what = "a whole-system update" if info["system"] else "an update"
        print()
        if draft:
            print("Making %s of %s a draft release of %s (devices do not see drafts)." % (what, tag, info["repository"]))
        else:
            print("This publishes %s, %s, for %s: every device that looks in %s finds it within half a day and "
                  "installs it at night (or when someone presses Install)." % (what, tag, info["label"], info["repository"]))
            if not yes:
                reply = answer if answer is not None else (input("Publish it now? [y/N] ") if sys.stdin.isatty() else "")
                if reply.strip().lower() not in ("y", "yes"):
                    print("Not published. The signed files are in %s; run this again with --draft to try it first, or "
                          "--yes to publish." % info["folder"])
                    return None
        print("Released %s: %s" % (tag, create_release(info, draft)))
        if draft:
            print("To try it: download %s from the draft (or use %s) and choose it on your own device's settings page "
                  "(Device -> Software). To publish it after: gh release edit %s --repo %s --draft=false --latest" % (
                      os.path.basename(info["path"]), info["path"], tag, info["repository"]))
        return tag
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    k = sub.add_parser("keygen", help="make your update key pair (once)")
    k.add_argument("--folder", default="~/companion-signing")
    c = sub.add_parser("check", help="check your private key matches this project")
    c.add_argument("--key", default=DEFAULT_KEY)
    s = sub.add_parser("sign", help="sign an update built without a key")
    s.add_argument("unsigned")
    s.add_argument("--key", default=DEFAULT_KEY)
    s.add_argument("--out")
    s.add_argument("--notes", help="what changed, as buyers see it (replaces the notes it was built with)")
    b = sub.add_parser("build", help="make an update from this copy of the project")
    b.add_argument("--version", required=True)
    b.add_argument("--stage-binary", required=True)
    b.add_argument("--key", default=DEFAULT_KEY)
    b.add_argument("--unsigned", action="store_true", help="make it without signing (sign it later with `sign`)")
    b.add_argument("--notes", default="")
    b.add_argument("--out", default="dist")
    b.add_argument("--min-version", default="")
    b.add_argument("--requirements")
    b.add_argument("--wheels")
    b.add_argument("--models")
    b.add_argument("--any-arch", action="store_true")
    b.add_argument("--os-packages", help="a folder of operating-system packages (.deb) for the update to install")
    b.add_argument("--device", choices=sorted(KINDS), default="pi",
                   help="which kind of device the update is for: pi (default) or tvbox")
    u = sub.add_parser("publish", help="download an update a workflow built, sign it, and release it to the devices")
    u.add_argument("source", help="the workflow run's link (or an .unsigned.update file)")
    u.add_argument("--key", default=DEFAULT_KEY)
    u.add_argument("--notes", help="what changed, as buyers see it (replaces the notes it was built with)")
    u.add_argument("--draft", action="store_true", help="make a draft release, which devices do not see, to try first")
    u.add_argument("--yes", action="store_true", help="publish without asking")
    u.add_argument("--artifact", help="which of the run's updates, if it made more than one")
    u.add_argument("--out", help="where to keep the signed files (default: dist/published)")
    w = sub.add_parser("build-system", help="make a whole-system update from a device image")
    w.add_argument("--image", help="a card image built by device/build-image.sh or tvbox/build-image.sh (.img or .img.xz)")
    w.add_argument("--tree", help="instead of an image, a folder holding the system")
    w.add_argument("--version", help="the version it holds (default: read from the system)")
    w.add_argument("--key", default=DEFAULT_KEY)
    w.add_argument("--unsigned", action="store_true", help="make it without signing (sign it later with `sign`)")
    w.add_argument("--notes", default="")
    w.add_argument("--out", default="dist")
    w.add_argument("--min-version", default="")
    w.add_argument("--work", help="where to unpack a compressed image (default: the system's temporary folder)")
    w.add_argument("--device", choices=sorted(KINDS), default="pi",
                   help="which kind of device the update is for: pi (default) or tvbox")
    args = parser.parse_args(argv)
    try:
        if args.command == "keygen":
            keygen(args.folder)
        elif args.command == "check":
            return 0 if check(args.key) else 1
        elif args.command == "sign":
            sign(args.unsigned, args.key, args.out, notes=args.notes)
        elif args.command == "publish":
            publish(args.source, args.key, args.notes, args.draft, args.yes, args.out, args.artifact)
        elif args.command == "build-system":
            if bool(args.image) == bool(args.tree):
                raise ReleaseError("give either --image or --tree")
            build_system(args.image, args.tree, args.version, None if args.unsigned else args.key, args.out, args.notes,
                         args.min_version, args.unsigned, args.device, work=args.work)
        else:
            if bool(args.requirements) != bool(args.wheels):
                raise ReleaseError("--requirements and --wheels go together")
            build(args.version, args.stage_binary, None if args.unsigned else args.key, args.out, args.notes,
                  args.min_version, args.requirements, args.wheels, args.models, args.any_arch, unsigned=args.unsigned,
                  kind=args.device, packages_folder=args.os_packages)
    except ReleaseError as error:
        print("release.py: %s" % error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
