"""Updates of the system itself (docs/32-updates.md, "Whole-system updates" and "Operating-system packages
and one-off steps"): the start-up script that puts a new system in, keeps a copy of the old one and puts it
back; the installer's side of both kinds; and the release tool that makes them."""
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from test_updates import INSTALLER, REPO, Health, Workshop, fake_app  # noqa: E402

SCRIPT = os.path.join(REPO, "device", "system-update", "companion-system-update")
ROOT_USER = os.getuid() == 0


def write(path, text="", mode=0o644, owner=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, mode)
    if owner is not None and ROOT_USER:
        os.chown(path, owner, owner)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def make_old_system(root):
    """A stand-in for a device's system partition, as a TV box has it (its data inside)."""
    write(os.path.join(root, "etc", "hostname"), "my-device\n")
    write(os.path.join(root, "etc", "default", "companion"), "COMPANION_TOUCH=on\n")
    write(os.path.join(root, "etc", "passwd"),
          "root:x:0:0::/root:/bin/sh\ncompanion:x:999:999::/var/lib/companion:/usr/sbin/nologin\n")
    write(os.path.join(root, "etc", "fstab"), "UUID=1234 / ext4 defaults 0 1\nLABEL=BOOT /boot vfat defaults 0 2\n")
    write(os.path.join(root, "etc", "machine-id"), "0123456789abcdef0123456789abcdef\n")
    write(os.path.join(root, "etc", "NetworkManager", "system-connections", "Home.nmconnection"), "[wifi]\nssid=Home\n", 0o600)
    write(os.path.join(root, "etc", "companion", "steps-done"), "0001-first.sh\n")
    write(os.path.join(root, "usr", "lib", "modules", "6.1-old", "kernel", "driver.ko"), "old kernel's driver")
    write(os.path.join(root, "usr", "bin", "old-tool"), "#!/bin/sh\n", 0o755)
    write(os.path.join(root, "opt", "companion", "core", "companion", "VERSION"), "2026.11.20\n")
    os.makedirs(os.path.join(root, "boot"))
    os.symlink("usr/bin", os.path.join(root, "bin"))
    os.symlink("../proc/self/mounts", os.path.join(root, "etc", "mtab"))
    os.symlink("/usr/share/zoneinfo/Australia/Sydney", os.path.join(root, "etc", "localtime"))
    write(os.path.join(root, "var", "lib", "companion", "memory.db"), "the character's memories", owner=999)
    write(os.path.join(root, "var", "lib", "companion", "characters", "mine.json"), "{}", owner=999)


def make_new_tree(tree):
    """A new system as an image has it: its own names for things, an empty data folder, its own kernel."""
    write(os.path.join(tree, "etc", "hostname"), "image\n")
    write(os.path.join(tree, "etc", "default", "companion"), "#COMPANION_TOUCH=on\n")
    write(os.path.join(tree, "etc", "passwd"),
          "root:x:0:0::/root:/bin/sh\ncompanion:x:990:990::/var/lib/companion:/usr/sbin/nologin\n")
    write(os.path.join(tree, "etc", "fstab"), "UUID=9999 / ext4 defaults 0 1\n")
    write(os.path.join(tree, "etc", "companion", "steps-done"), "0001-first.sh\n0002-second.sh\n")
    write(os.path.join(tree, "usr", "lib", "modules", "6.6-new", "kernel", "driver.ko"), "new kernel's driver")
    write(os.path.join(tree, "usr", "bin", "new-tool"), "#!/bin/sh\n", 0o755)
    write(os.path.join(tree, "opt", "companion", "core", "companion", "VERSION"), "2026.12.5\n")
    os.makedirs(os.path.join(tree, "var", "lib", "companion"))
    os.makedirs(os.path.join(tree, "boot"))
    os.symlink("usr/bin", os.path.join(tree, "bin"))
    os.symlink("../proc/self/mounts", os.path.join(tree, "etc", "mtab"))
    os.symlink("/usr/share/zoneinfo/Etc/UTC", os.path.join(tree, "etc", "localtime"))


def system_tar(tree, out):
    """system.tar.xz of a tree, as release.py build-system makes it."""
    with open(out, "wb") as f:
        tar = subprocess.Popen(["tar", "--numeric-owner", "--xattrs", "--xattrs-include=*", "--acls", "-C", tree,
                                "-cf", "-", "."], stdout=subprocess.PIPE)
        subprocess.run(["xz", "-T0", "-1"], stdin=tar.stdout, stdout=f, check=True)
        tar.stdout.close()
        tar.wait()
    with open(out, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def system_bundle(path, system_xz, manifest=None, signature=b"not checked by the start-up system"):
    with tarfile.open(path, "w:") as t:
        for name, data in (("manifest.json", json.dumps(manifest or {}).encode()), ("manifest.sig", signature)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        t.add(system_xz, "system.tar.xz")


class StartUpScript:
    """companion-system-update run on folders, as the start-up system runs it on the partitions."""

    def __init__(self, folder):
        self.root = os.path.join(folder, "root")
        self.store = os.path.join(self.root, ".companion-system-update")
        self.run_dir = os.path.join(folder, "run")
        os.makedirs(self.store)

    def state(self):
        return dict(line.split("=", 1) for line in read(os.path.join(self.store, "state")).splitlines())

    def set_state(self, **values):
        state = {"STATE": "", "VERSION": "", "BUNDLE": "", "SHA256": "", "ATTEMPTS": "0", "RESTORES": "0"}
        state.update({k: str(v) for k, v in values.items()})
        write(os.path.join(self.store, "state"), "".join("%s=%s\n" % kv for kv in state.items()))

    def start(self, kernel="6.1-old"):
        env = dict(os.environ, COMPANION_SU_TEST="1", COMPANION_SU_ROOT=self.root, COMPANION_SU_STORE=self.store,
                   COMPANION_SU_DATA=os.path.join(self.root, "var", "lib", "companion"), COMPANION_SU_KVER=kernel,
                   COMPANION_SU_RUN=self.run_dir, COMPANION_SU_LIVE_STORE="/.companion-system-update")
        done = subprocess.run(["sh", SCRIPT], env=env, capture_output=True, text=True, timeout=300)
        self.said = done.stdout + done.stderr
        return done.returncode


class StartUpScriptTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.su = StartUpScript(self.dir.name)
        make_old_system(self.su.root)
        tree = os.path.join(self.dir.name, "tree")
        make_new_tree(tree)
        if ROOT_USER and shutil.which("setcap"):
            write(os.path.join(tree, "usr", "bin", "ping"), "#!/bin/sh\n", 0o755)
            subprocess.run(["setcap", "cap_net_raw+ep", os.path.join(tree, "usr", "bin", "ping")], check=True)
        xz = os.path.join(self.dir.name, "system.tar.xz")
        self.digest = system_tar(tree, xz)
        system_bundle(os.path.join(self.su.store, "system-2026.12.5.update"), xz)
        os.remove(xz)

    def tearDown(self):
        self.dir.cleanup()

    def here(self, *path):
        return os.path.join(self.su.root, *path)

    def stage(self):
        self.su.set_state(STATE="staged", VERSION="2026.12.5", BUNDLE="system-2026.12.5.update", SHA256=self.digest)

    def test_a_new_system_goes_in_with_the_devices_own_files_and_data_kept(self):
        self.stage()
        self.assertEqual(self.su.start(), 0)
        state = self.su.state()
        self.assertEqual((state["STATE"], state["ATTEMPTS"]), ("trial", "1"), self.su.said)
        # The new system's files, and none of the old one's.
        self.assertTrue(os.path.isfile(self.here("usr", "bin", "new-tool")))
        self.assertFalse(os.path.exists(self.here("usr", "bin", "old-tool")))
        self.assertEqual(read(self.here("opt", "companion", "core", "companion", "VERSION")), "2026.12.5\n")
        # The device's own files.
        self.assertEqual(read(self.here("etc", "hostname")), "my-device\n")
        self.assertEqual(read(self.here("etc", "default", "companion")), "COMPANION_TOUCH=on\n", "the touch switch")
        self.assertEqual(read(self.here("etc", "machine-id")), "0123456789abcdef0123456789abcdef\n")
        self.assertIn("ssid=Home", read(self.here("etc", "NetworkManager", "system-connections", "Home.nmconnection")))
        self.assertEqual(read(self.here("etc", "companion", "steps-done")), "0001-first.sh\n", "the device's own record")
        self.assertIn("UUID=1234 /", read(self.here("etc", "fstab")), "its own partitions")
        self.assertEqual(os.readlink(self.here("etc", "localtime")), "/usr/share/zoneinfo/Australia/Sydney", "its time zone")
        self.assertEqual(os.readlink(self.here("etc", "mtab")), "../proc/self/mounts", "a link into /proc, as a link")
        # The data, in place; the running kernel's drivers kept beside the new system's.
        self.assertEqual(read(self.here("var", "lib", "companion", "memory.db")), "the character's memories")
        self.assertTrue(os.path.isfile(self.here("usr", "lib", "modules", "6.1-old", "kernel", "driver.ko")))
        self.assertTrue(os.path.isfile(self.here("usr", "lib", "modules", "6.6-new", "kernel", "driver.ko")))
        self.assertEqual(os.readlink(self.here("bin")), "usr/bin")
        self.assertTrue(os.path.isdir(self.here("boot")), "the boot partition's mount point")
        for folder in ("proc", "sys", "dev", "run", "tmp"):
            self.assertTrue(os.path.isdir(self.here(folder)), folder)
        self.assertFalse(os.path.exists(self.here(".companion-keep")))
        self.assertTrue(os.path.isfile(os.path.join(self.su.store, "previous.tar.xz")), "a copy of the old system")
        if ROOT_USER:
            self.assertEqual(os.stat(self.here("var", "lib", "companion", "memory.db")).st_uid, 990,
                             "the data given to the service user as the new system numbers it")
            self.assertEqual(os.stat(self.here("var", "lib", "companion", "characters", "mine.json")).st_gid, 990)
        if ROOT_USER and shutil.which("getcap"):
            self.assertIn("cap_net_raw", subprocess.run(["getcap", self.here("usr", "bin", "ping")],
                                                        capture_output=True, text=True).stdout, "capabilities kept")
        # What the new system's start is given: start again if it does not say it works.
        units = os.path.join(self.su.run_dir, "systemd", "system")
        guard = read(os.path.join(units, "companion-trial-guard.service"))
        self.assertIn("grep -qx STATE=trial /.companion-system-update/state", guard)
        self.assertIn("systemctl --no-block reboot", guard)
        self.assertTrue(os.path.islink(os.path.join(units, "timers.target.wants", "companion-trial-guard.timer")))
        self.assertIn("systemctl --force reboot", read(os.path.join(units, "emergency.service.d", "companion-trial.conf")))

    def test_three_starts_without_an_answer_put_the_old_system_back(self):
        self.stage()
        self.su.start()
        for attempt in (2, 3):
            self.su.start()
            self.assertEqual((self.su.state()["STATE"], self.su.state()["ATTEMPTS"]), ("trial", str(attempt)))
        write(self.here("var", "lib", "companion", "made-on-trial.txt"), "kept", owner=990)
        self.su.start()
        self.assertEqual(self.su.state()["STATE"], "restored", self.su.said)
        self.assertTrue(os.path.isfile(self.here("usr", "bin", "old-tool")))
        self.assertFalse(os.path.exists(self.here("usr", "bin", "new-tool")))
        self.assertFalse(os.path.exists(self.here("usr", "lib", "modules", "6.6-new")))
        self.assertEqual(read(self.here("opt", "companion", "core", "companion", "VERSION")), "2026.11.20\n")
        self.assertEqual(read(self.here("etc", "hostname")), "my-device\n")
        self.assertEqual(os.readlink(self.here("etc", "mtab")), "../proc/self/mounts")
        self.assertEqual(read(self.here("var", "lib", "companion", "memory.db")), "the character's memories")
        self.assertEqual(read(self.here("var", "lib", "companion", "made-on-trial.txt")), "kept",
                         "what the device saved on trial is kept too")
        if ROOT_USER:
            for name in ("memory.db", "made-on-trial.txt"):
                self.assertEqual(os.stat(self.here("var", "lib", "companion", name)).st_uid, 999, name)
        self.su.start()
        self.assertEqual(self.su.state()["STATE"], "restored", "finished: later starts leave it alone")

    def test_an_old_system_that_cannot_go_back_still_leaves_the_data_in_its_place(self):
        self.stage()
        self.su.start()
        # The copy of the old system damaged: its end cut off, so xz fails after tar has unpacked everything
        # (with the data folder, empty, as the copy has it).
        copy = os.path.join(self.su.store, "previous.tar.xz")
        with open(copy, "rb") as f:
            whole = f.read()
        with open(copy, "wb") as f:
            f.write(whole[:-12])
        for _ in range(3):
            self.su.start()
        state = self.su.state()
        self.assertEqual((state["STATE"], state["RESTORES"]), ("failed", "3"), self.su.said)
        log = read(os.path.join(self.su.store, "log"))
        self.assertIn("unpacking the old system failed (read: ok, xz: failed, tar: ok)", log)
        self.assertIn("could not be put back", log)
        self.assertEqual(read(self.here("var", "lib", "companion", "memory.db")), "the character's memories",
                         "the data back in its place, not left set aside")
        self.assertFalse(os.path.exists(self.here(".companion-keep")))

    def test_a_damaged_update_changes_nothing(self):
        self.su.set_state(STATE="staged", VERSION="2026.12.5", BUNDLE="system-2026.12.5.update", SHA256="0" * 64)
        self.su.start()
        self.assertEqual(self.su.state()["STATE"], "failed")
        self.assertIn("damaged", read(os.path.join(self.su.store, "log")))
        self.assertTrue(os.path.isfile(self.here("usr", "bin", "old-tool")))
        self.assertFalse(os.path.exists(os.path.join(self.su.store, "previous.tar.xz")))
        self.su.set_state(STATE="staged", VERSION="2026.12.5", BUNDLE="../elsewhere.update", SHA256=self.digest)
        self.su.start()
        self.assertEqual(self.su.state()["STATE"], "failed", "a strange name is not followed")
        self.assertTrue(os.path.isfile(self.here("usr", "bin", "old-tool")))

    def test_a_power_cut_while_the_new_system_goes_in_is_taken_up_at_the_next_start(self):
        self.stage()
        self.su.start()
        # As if the power went part-way: the data set aside, half the system cleared, the state still "writing".
        os.makedirs(self.here(".companion-keep"))
        os.rename(self.here("var", "lib", "companion"), self.here(".companion-keep", "var-lib-companion"))
        shutil.rmtree(self.here("etc"))
        shutil.rmtree(self.here("usr", "bin"))
        self.su.set_state(STATE="writing", VERSION="2026.12.5", BUNDLE="system-2026.12.5.update", SHA256=self.digest)
        self.su.start()
        self.assertEqual(self.su.state()["STATE"], "trial", self.su.said)
        self.assertTrue(os.path.isfile(self.here("usr", "bin", "new-tool")))
        self.assertEqual(read(self.here("etc", "hostname")), "my-device\n", "from what was kept before the power went")
        self.assertEqual(read(self.here("var", "lib", "companion", "memory.db")), "the character's memories")

    def test_a_change_of_the_running_systems_packages_cut_short_is_undone(self):
        # What the installer does before changing packages: a copy of the system as it is.
        copy = os.path.join(self.su.store, "previous.tar.xz")
        with open(copy, "wb") as f:
            tar = subprocess.Popen(["tar", "--numeric-owner", "-C", self.su.root, "-cf", "-",
                                    "--exclude=./.companion-system-update", "--exclude=./var/lib/companion/*", "."],
                                   stdout=subprocess.PIPE)
            subprocess.run(["xz", "-1"], stdin=tar.stdout, stdout=f, check=True)
            tar.stdout.close()
            tar.wait()
        # Then the power went while packages went in.
        os.remove(self.here("usr", "bin", "old-tool"))
        write(self.here("usr", "bin", "half-installed"), "x")
        write(self.here("etc", "NetworkManager", "system-connections", "Cafe.nmconnection"), "ssid=Cafe", 0o600)
        self.su.set_state(STATE="changing", VERSION="2026.12.5")
        self.su.start()
        self.assertEqual(self.su.state()["STATE"], "restored", self.su.said)
        self.assertTrue(os.path.isfile(self.here("usr", "bin", "old-tool")))
        self.assertFalse(os.path.exists(self.here("usr", "bin", "half-installed")))
        self.assertTrue(os.path.isfile(self.here("etc", "NetworkManager", "system-connections", "Cafe.nmconnection")),
                        "Wi-Fi saved since the copy is kept")
        self.assertEqual(read(self.here("var", "lib", "companion", "memory.db")), "the character's memories")

    def test_nothing_happens_without_a_waiting_update(self):
        self.assertEqual(self.su.start(), 0)
        self.assertTrue(os.path.isfile(self.here("usr", "bin", "old-tool")))
        self.assertFalse(os.path.exists(os.path.join(self.su.store, "state")))
        self.assertFalse(os.path.exists(self.su.run_dir))


UPDATE_ADDRESS = "https://github.com/seafire220/update-repo/releases/latest/download/latest.json"


def device_system(tree, public_key, version="2026.12.5", product=None, kernels=("6.6-new",)):
    """A system as a device image has it, enough for the release tool's checks."""
    release = os.path.join(tree, "opt", "companion", "releases", version)
    write(os.path.join(release, "core", "companion", "VERSION"), version + "\n")
    write(os.path.join(release, "share", "update.json"),
          json.dumps(dict({"url": UPDATE_ADDRESS}, **({"product": product} if product else {}))))
    shutil.copyfile(public_key, os.path.join(release, "share", "update-key.pem"))
    os.symlink("releases/" + version, os.path.join(tree, "opt", "companion", "current"))
    for need in ("opt/companion/updater/companion-update.py", "opt/companion/updater/companion-system-update",
                 "etc/initramfs-tools/hooks/companion-system-update",
                 "etc/initramfs-tools/scripts/local-premount/companion-system-update"):
        write(os.path.join(tree, need), "#!/bin/sh\n", 0o755)
    for kernel in kernels:
        write(os.path.join(tree, "usr", "lib", "modules", kernel, "modules.dep"), "")
    write(os.path.join(tree, "etc", "hostname"), "image\n")
    os.makedirs(os.path.join(tree, "var", "lib", "companion"), exist_ok=True)
    write(os.path.join(tree, "var", "lib", "companion", "made-by-the-image.json"), "{}")


class ReleaseToolTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.shop = Workshop(self.dir.name)
        self.tree = os.path.join(self.dir.name, "tree")
        device_system(self.tree, self.shop.public)

    def tearDown(self):
        self.dir.cleanup()

    def build(self, **kw):
        out = os.path.join(self.dir.name, "dist")
        return self.shop.tool.build_system(tree=self.tree, out=out, public_key=self.shop.public,
                                           **dict({"unsigned": True}, **kw))

    def test_a_whole_system_update_is_made_from_a_system_and_signed_on_the_owners_computer(self):
        unsigned = self.build()
        self.assertTrue(unsigned.endswith("companion-2026.12.5-system.unsigned.update"))
        signed = self.shop.tool.sign(unsigned, self.shop.private, public_key=self.shop.public,
                                     notes="Fixes the sound on some boards.")
        self.assertTrue(signed.endswith("companion-2026.12.5-system.update"))
        with open(os.path.join(os.path.dirname(signed), "latest.json")) as f:
            latest = json.load(f)
        self.assertEqual((latest["kind"], latest["version"], latest["url"]),
                         ("system", "2026.12.5", "companion-2026.12.5-system.update"))
        from companion import updates
        manifest = updates.read_update(signed, self.shop.public, installed="2026.11.20")
        self.assertEqual((manifest["kind"], manifest["kernels"]), ("system", ["6.6-new"]))
        self.assertEqual((manifest["notes"], latest["notes"]), ("Fixes the sound on some boards.",) * 2)
        self.assertGreater(manifest["system_unpacked"], 0)
        with tarfile.open(signed) as t:
            self.assertEqual(t.getnames(), ["manifest.json", "manifest.sig", "system.tar.xz"])
            names = subprocess.run(["tar", "-tJf", "-"], input=t.extractfile("system.tar.xz").read(),
                                   capture_output=True).stdout.decode().split()
        self.assertIn("./opt/companion/current", names)
        self.assertIn("./var/lib/companion/", names, "the data folder itself")
        self.assertNotIn("./var/lib/companion/made-by-the-image.json", names, "but nothing in it: devices keep theirs")
        with self.assertRaises(updates.UpdateError):
            updates.read_update(signed, self.shop.public, installed="2026.12.5")    # not newer
        with self.assertRaises(updates.UpdateError):
            updates.read_update(signed, self.shop.public, installed="2026.11.20", product="companion-tvbox")

    def test_a_system_devices_could_not_go_on_with_is_refused(self):
        tool = self.shop.tool
        with self.assertRaisesRegex(tool.ReleaseError, "not 2026.12.6"):
            self.build(version="2026.12.6")
        with self.assertRaisesRegex(tool.ReleaseError, "TV boxes"):
            self.build(kind="tvbox")
        os.remove(os.path.join(self.tree, "etc", "initramfs-tools", "hooks", "companion-system-update"))
        with self.assertRaisesRegex(tool.ReleaseError, "later whole-system updates"):
            self.build()
        write(os.path.join(self.tree, "etc", "initramfs-tools", "hooks", "companion-system-update"), "#!/bin/sh\n", 0o755)
        write(os.path.join(self.tree, "root", ".ssh", "authorized_keys"), "ssh-ed25519 AAAA test")
        with self.assertRaisesRegex(tool.ReleaseError, "SSH"):
            self.build()
        os.remove(os.path.join(self.tree, "root", ".ssh", "authorized_keys"))
        _, stranger = __import__("test_updates").make_key(self.dir.name, "stranger")
        shutil.copyfile(stranger, os.path.join(self.tree, "opt", "companion", "releases", "2026.12.5", "share",
                                               "update-key.pem"))
        with self.assertRaisesRegex(tool.ReleaseError, "different update key"):
            self.build()

    def test_ordinary_updates_carry_one_off_steps_and_packages(self):
        tool = self.shop.tool
        write(os.path.join(tool.STEPS, "0001-fix-boot.sh"), "echo fixed\n", 0o755)
        packages = os.path.join(self.dir.name, "debs")
        write(os.path.join(packages, "libfoo1_1.2-1_arm64.deb"), "a package")
        write(os.path.join(packages, "foo-data_1.2-1_all.deb"), "another")
        built = self.shop.make("2026.12.1")
        with tarfile.open(built) as t:
            manifest = json.loads(t.extractfile("manifest.json").read())
        self.assertEqual((manifest["steps"], manifest["os_packages"]), (["0001-fix-boot.sh"], []))
        built = tool.build("2026.12.2", self.shop.stage, self.shop.private, os.path.join(self.dir.name, "d2"),
                           any_arch=True, public_key=self.shop.public, packages_folder=packages)
        with tarfile.open(built) as t:
            manifest = json.loads(t.extractfile("manifest.json").read())
        self.assertEqual(manifest["os_packages"], ["foo-data_1.2-1_all.deb", "libfoo1_1.2-1_arm64.deb"])
        payload = __import__("test_updates").payload_of(built)
        self.assertEqual(payload["os/libfoo1_1.2-1_arm64.deb"], b"a package")
        self.assertIn("steps/0001-fix-boot.sh", payload)
        self.assertIn("system/companion-system-update", payload, "the start-up system's part rides along")
        write(os.path.join(packages, "bar_1.0_amd64.deb"), "for a PC")
        with self.assertRaisesRegex(tool.ReleaseError, "not a package for the devices"):
            tool.build("2026.12.3", self.shop.stage, self.shop.private, os.path.join(self.dir.name, "d3"),
                       any_arch=True, public_key=self.shop.public, packages_folder=packages)


class SystemInstallerTest(unittest.TestCase):
    """device/updater/companion-update.py's side of system updates, against a stand-in device."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = self.dir.name
        self.shop = Workshop(root)
        self.app = fake_app(root, "2026.11.20", self.shop.public, url=UPDATE_ADDRESS)
        self.data = os.path.join(root, "data")
        self.etc = os.path.join(root, "etc-root")
        self.store = os.path.join(root, "store")
        self.cmdline_txt = os.path.join(root, "cmdline.txt")
        self.proc_cmdline = os.path.join(root, "proc-cmdline")
        self.rebooted = os.path.join(root, "rebooted")
        self.live = os.path.join(root, "live-root")
        self.installed_debs = os.path.join(root, "apt.log")
        os.makedirs(os.path.join(self.data, "updates"))
        os.makedirs(self.etc)
        write(self.cmdline_txt, "console=tty1 root=PARTUUID=1234-02 rootfstype=ext4 rootwait quiet ro\n")
        write(self.proc_cmdline, "console=tty1 root=PARTUUID=1234-02 rootfstype=ext4 rootwait quiet ro\n")
        write(os.path.join(self.live, "usr", "bin", "tool"), "the system as it is")
        self.calls = os.path.join(root, "systemctl.log")
        self.systemctl = os.path.join(root, "systemctl")
        write(self.systemctl, "#!/bin/sh\necho \"$@\" >> %s\ncase \"$1\" in is-active) echo active;; show) echo 0;; esac\n"
              % self.calls, 0o755)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Health)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def env(self, **more):
        env = dict(os.environ, COMPANION_APP=self.app, COMPANION_DATA=self.data, COMPANION_ETC=self.etc,
                   COMPANION_SYSTEMCTL=self.systemctl, COMPANION_HEALTH_WAIT="3", COMPANION_STAGE_WATCH="0",
                   COMPANION_HEALTH="http://127.0.0.1:%d/api/health" % self.server.server_address[1],
                   COMPANION_SYSTEM_STORE=self.store, COMPANION_BOOT_CONFIG=self.cmdline_txt,
                   COMPANION_CMDLINE=self.proc_cmdline, COMPANION_REBOOT="touch %s" % self.rebooted,
                   COMPANION_INITRAMFS_READY="yes", COMPANION_SYSTEM_SIZE="20000000", COMPANION_LIVE_ROOT=self.live,
                   COMPANION_OS_INSTALL="sh -c 'echo \"$@\" >> %s' apt" % self.installed_debs)
        env.update(more)
        return env

    def run_installer(self, request=None, boot=False, **env):
        if request is not None:
            with open(os.path.join(self.data, "updates", "request.json"), "w") as f:
                json.dump(request, f)
        args = [sys.executable, INSTALLER] + (["--boot"] if boot else [])
        done = subprocess.run(args, env=self.env(**env), capture_output=True, text=True, timeout=300)
        self.output = done.stdout + done.stderr
        try:
            with open(os.path.join(self.data, "updates", "status.json")) as f:
                return done.returncode, json.load(f)
        except OSError:
            return done.returncode, {}

    def state(self):
        with open(os.path.join(self.store, "state")) as f:
            return dict(line.split("=", 1) for line in f.read().splitlines())

    def system_bundle(self, version="2026.12.5"):
        tree = os.path.join(self.dir.name, "tree-" + version)
        device_system(tree, self.shop.public, version)
        built = self.shop.tool.build_system(tree=tree, key=self.shop.private, out=os.path.join(self.dir.name, "sys"),
                                            public_key=self.shop.public)
        target = os.path.join(self.data, "updates", os.path.basename(built))
        os.replace(built, target)
        return target

    def test_a_whole_system_update_is_checked_kept_by_root_and_put_in_at_the_next_start(self):
        bundle = self.system_bundle()
        code, status = self.run_installer({"do": "install", "bundle": bundle})
        self.assertEqual((code, status["state"], status["kind"]), (0, "installing", "system"), self.output)
        state = self.state()
        self.assertEqual((state["STATE"], state["VERSION"], state["BUNDLE"]),
                         ("staged", "2026.12.5", "system-2026.12.5.update"))
        with tarfile.open(os.path.join(self.store, state["BUNDLE"])) as t:
            manifest = json.loads(t.extractfile("manifest.json").read())
        self.assertEqual(state["SHA256"], manifest["system_sha256"])
        self.assertEqual(os.stat(self.store).st_mode & 0o777, 0o700, "the store is root's alone")
        self.assertEqual(os.stat(os.path.join(self.store, state["BUNDLE"])).st_mode & 0o777, 0o600)
        self.assertFalse(os.path.exists(bundle), "moved out of the service's reach")
        with open(self.cmdline_txt) as f:
            self.assertEqual(f.read(), "console=tty1 root=PARTUUID=1234-02 rootfstype=ext4 rootwait quiet ro "
                                       "companion.system_update=root panic=10\n")
        self.assertTrue(os.path.exists(self.rebooted))

    def test_a_device_whose_start_up_system_cannot_do_it_refuses(self):
        bundle = self.system_bundle()
        code, status = self.run_installer({"do": "install", "bundle": bundle}, COMPANION_INITRAMFS_READY="no")
        self.assertEqual((code, status["state"]), (1, "failed"))
        self.assertIn("install the latest ordinary update first", status["message"])
        self.assertFalse(os.path.exists(self.rebooted))
        with open(self.cmdline_txt) as f:
            self.assertNotIn("companion.system_update", f.read())

    def staged_trial(self, **values):
        os.makedirs(self.store, mode=0o700, exist_ok=True)
        write(os.path.join(self.store, "state"), "".join("%s=%s\n" % kv for kv in dict(
            {"STATE": "trial", "VERSION": "2026.12.5", "BUNDLE": "system-2026.12.5.update", "SHA256": "ab" * 32,
             "ATTEMPTS": "1", "RESTORES": "0"}, **values).items()))
        write(os.path.join(self.store, "info.json"), json.dumps({"kind": "system", "version": "2026.12.5",
                                                                 "previous": "2026.11.20", "kernels": ["6.6-new"]}))
        write(os.path.join(self.store, "system-2026.12.5.update"), "the update")
        write(os.path.join(self.store, "previous.tar.xz"), "the copy")
        write(os.path.join(self.store, "panic-added"), "1\n")
        write(os.path.join(self.store, "log"), "2026-12-05 03:00:00 the new system is in; starting it\n")
        for path in (self.cmdline_txt, self.proc_cmdline):
            write(path, "console=tty1 root=PARTUUID=1234-02 rootwait quiet ro companion.system_update=root panic=10\n")

    def test_at_start_a_new_system_that_answers_is_confirmed_and_tidied_away(self):
        self.staged_trial()
        Health.version = "2026.12.5"
        code, status = self.run_installer(boot=True)
        self.assertEqual((code, status["state"], status["kind"]), (0, "installed", "system"), self.output)
        self.assertIn("Updated the whole system from 2026.11.20 to 2026.12.5", status["message"])
        self.assertIn("still starts its own kernel", status["message"])
        with open(self.cmdline_txt) as f:
            self.assertEqual(f.read(), "console=tty1 root=PARTUUID=1234-02 rootwait quiet ro\n", "trigger and panic=10 gone")
        self.assertEqual(sorted(os.listdir(self.store)), ["last-log"], "the update and the copy are removed")
        self.assertFalse(os.path.exists(self.rebooted))

    def test_at_start_a_new_system_that_does_not_answer_is_sent_back(self):
        self.staged_trial()
        Health.version = "2026.11.20"
        code, status = self.run_installer(boot=True)
        self.assertEqual((code, status["state"]), (1, "installing"))
        self.assertIn("put the old one back", status["message"])
        self.assertEqual(self.state()["ATTEMPTS"], "3", "the next start puts the old system back")
        self.assertTrue(os.path.exists(self.rebooted))

    def test_at_start_what_the_start_up_system_undid_or_refused_is_reported(self):
        self.staged_trial(STATE="restored")
        code, status = self.run_installer(boot=True)
        self.assertEqual((code, status["state"]), (0, "rolled back"), self.output)
        self.assertIn("did not start properly", status["message"])
        with open(self.cmdline_txt) as f:
            self.assertNotIn("companion.system_update", f.read())
        self.staged_trial(STATE="failed")
        write(os.path.join(self.store, "log"), "2026-12-05 03:00:00 the update file is damaged: nothing changed\n")
        code, status = self.run_installer(boot=True)
        self.assertEqual(status["state"], "failed")
        self.assertIn("the update file is damaged: nothing changed", status["message"])

    def test_a_waiting_update_whose_trigger_was_lost_is_started_again_once(self):
        self.staged_trial(STATE="staged")
        write(self.proc_cmdline, "console=tty1 root=PARTUUID=1234-02 rootwait quiet ro\n")   # this start had none
        code, status = self.run_installer(boot=True)
        self.assertEqual(status["state"], "installing")
        self.assertTrue(os.path.exists(self.rebooted))
        os.remove(self.rebooted)
        write(self.proc_cmdline, "console=tty1 root=PARTUUID=1234-02 rootwait quiet ro companion.system_update=root\n")
        code, status = self.run_installer(boot=True)
        self.assertEqual(status["state"], "failed", "the start-up system had its chance and did nothing")
        self.assertFalse(os.path.exists(self.rebooted))
        with open(self.cmdline_txt) as f:
            self.assertNotIn("companion.system_update", f.read())

    def test_a_trigger_left_with_nothing_waiting_is_taken_away(self):
        os.makedirs(self.store, mode=0o700)
        write(self.cmdline_txt, "console=tty1 root=PARTUUID=1234-02 rootwait companion.system_update=root\n")
        code, _ = self.run_installer(boot=True)
        self.assertEqual(code, 0)
        with open(self.cmdline_txt) as f:
            self.assertEqual(f.read(), "console=tty1 root=PARTUUID=1234-02 rootwait\n")

    def packages_update(self, step="echo ran > \"$COMPANION_ROOT/step-ran\"\n"):
        write(os.path.join(self.shop.tool.STEPS, "0001-first.sh"), step, 0o755)
        packages = os.path.join(self.dir.name, "debs")
        write(os.path.join(packages, "libfoo1_1.2-1_arm64.deb"), "a package")
        built = self.shop.tool.build("2026.12.1", self.shop.stage, self.shop.private, os.path.join(self.dir.name, "d"),
                                     any_arch=True, public_key=self.shop.public, packages_folder=packages)
        target = os.path.join(self.data, "updates", os.path.basename(built))
        os.replace(built, target)
        return target

    def test_an_update_with_packages_keeps_a_copy_then_restarts_to_try_the_change(self):
        bundle = self.packages_update()
        code, status = self.run_installer({"do": "install", "bundle": bundle})
        self.assertEqual((code, status["state"], status["kind"]), (0, "installing", "packages"), self.output)
        self.assertIn("1 operating-system package", status["message"])
        self.assertTrue(os.path.isfile(os.path.join(self.store, "previous.tar.xz")), "a copy of the system first")
        self.assertEqual((self.state()["STATE"], self.state()["ATTEMPTS"]), ("trial", "0"))
        with open(self.cmdline_txt) as f:
            self.assertIn("companion.system_update=root", f.read())
        with open(os.path.join(self.etc, "step-ran")) as f:
            self.assertEqual(f.read(), "ran\n")
        with open(os.path.join(self.etc, "etc", "companion", "steps-done")) as f:
            self.assertEqual(f.read(), "0001-first.sh\n")
        with open(self.installed_debs) as f:
            self.assertIn("/os/libfoo1_1.2-1_arm64.deb", f.read())
        self.assertEqual(os.readlink(os.path.join(self.app, "current")), "releases/2026.12.1")
        self.assertTrue(os.path.exists(self.rebooted))
        self.assertFalse(os.path.exists(bundle))
        # The next start: the changed system answers, so it is kept.
        os.remove(self.rebooted)
        Health.version = "2026.12.1"
        write(self.proc_cmdline, "console=tty1 root=PARTUUID=1234-02 rootwait companion.system_update=root\n")
        code, status = self.run_installer(boot=True)
        self.assertEqual((code, status["state"]), (0, "installed"), self.output)
        self.assertEqual(os.readlink(os.path.join(self.app, "previous")), "releases/2026.11.20")
        with open(self.cmdline_txt) as f:
            self.assertNotIn("companion.system_update", f.read())
        self.assertEqual(sorted(os.listdir(self.store)), ["last-log"] if os.path.exists(
            os.path.join(self.store, "last-log")) else [])

    def test_a_step_that_fails_restarts_to_put_the_system_back(self):
        bundle = self.packages_update(step="echo 'the boot settings were not as expected' >&2\nexit 3\n")
        code, status = self.run_installer({"do": "install", "bundle": bundle})
        self.assertEqual((code, status["state"]), (1, "installing"))
        self.assertIn("restarting to put the system back", status["message"])
        self.assertEqual(self.state()["STATE"], "changing", "the start-up system puts the copy back")
        self.assertTrue(os.path.exists(self.rebooted))
        self.assertFalse(os.path.exists(self.installed_debs), "no packages after a failed step")
        # As the start-up system leaves it once the copy is back:
        write(os.path.join(self.store, "state"), "STATE=restored\nVERSION=2026.12.1\nBUNDLE=\nSHA256=\nATTEMPTS=0\nRESTORES=1\n")
        code, status = self.run_installer(boot=True)
        self.assertEqual(status["state"], "rolled back")
        self.assertIn("the boot settings were not as expected", status["message"])

    def test_steps_already_run_need_no_copy_and_no_restart(self):
        write(os.path.join(self.etc, "etc", "companion", "steps-done"), "0001-first.sh\n")
        write(os.path.join(self.shop.tool.STEPS, "0001-first.sh"), "exit 1\n", 0o755)
        bundle = self.shop.make("2026.12.1")
        target = os.path.join(self.data, "updates", os.path.basename(bundle))
        os.replace(bundle, target)
        Health.version = "2026.12.1"
        code, status = self.run_installer({"do": "install", "bundle": target})
        self.assertEqual((code, status["state"]), (0, "installed"), self.output)
        self.assertFalse(os.path.exists(os.path.join(self.store, "previous.tar.xz")))
        self.assertFalse(os.path.exists(self.rebooted))


FAKE_GH = """import json, os, shutil, sys
args = sys.argv[1:]
with open(os.environ["GH_FAKE_LOG"], "a") as f:
    f.write(json.dumps(args) + "\\n")
if args[:2] == ["auth", "status"] or args[:2] == ["release", "create"]:
    sys.exit(0)
if args[0] == "api":
    print("\\n".join(os.environ["GH_FAKE_ARTIFACTS"].split()))
    sys.exit(0)
if args[:2] == ["run", "download"]:
    folder = args[args.index("--dir") + 1]
    os.makedirs(folder, exist_ok=True)
    shutil.copy(os.environ["GH_FAKE_UPDATE"], folder)
    sys.exit(0)
sys.exit(1)
"""


class PublishTest(unittest.TestCase):
    """release.py publish: from a workflow run to a release in the devices' own update repository, with GitHub's
    command-line tool stood in for."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.shop = Workshop(self.dir.name)
        self.log = os.path.join(self.dir.name, "gh.log")
        fake = os.path.join(self.dir.name, "gh.py")
        write(fake, FAKE_GH)
        self.env = {"COMPANION_GH": "%s %s" % (sys.executable, fake), "GH_FAKE_LOG": self.log}

    def tearDown(self):
        self.dir.cleanup()

    def calls(self):
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    def publish(self, kind="pi", artifacts=None, **kw):
        unsigned = self.shop.tool.build("2026.12.1", self.shop.stage, None, os.path.join(self.dir.name, "built-" + kind),
                                        any_arch=True, public_key=self.shop.public, unsigned=True, kind=kind,
                                        notes="Kinder greetings")
        env = dict(self.env, GH_FAKE_UPDATE=unsigned,
                   GH_FAKE_ARTIFACTS=artifacts or os.path.basename(unsigned).replace(".unsigned.update", "-unsigned"))
        with unittest.mock.patch.dict(os.environ, env):
            return self.shop.tool.publish("https://github.com/seafire220/repo/actions/runs/4242", self.shop.private,
                                          out=os.path.join(self.dir.name, "published"), public_key=self.shop.public, **kw)

    def release_call(self):
        return next((c for c in self.calls() if c[:2] == ["release", "create"]), None)

    def test_an_update_from_a_run_is_signed_and_released_where_its_devices_look(self):
        self.assertEqual(self.publish(yes=True), "v2026.12.1")
        download = next(c for c in self.calls() if c[:2] == ["run", "download"])
        self.assertEqual(download[2:6], ["4242", "--repo", "seafire220/repo", "--name"])
        call = self.release_call()
        self.assertEqual(call[2:5], ["v2026.12.1", "--repo", "seafire220/update-repo"])
        self.assertIn("--latest", call)
        self.assertIn("Kinder greetings", call[call.index("--notes") + 1])
        signed, latest = call[-2:]
        self.assertTrue(signed.endswith("companion-2026.12.1.update") and os.path.isfile(signed))
        with open(latest) as f:
            self.assertEqual(json.load(f)["url"], "companion-2026.12.1.update")
        from companion import updates
        self.assertEqual(updates.read_update(signed, self.shop.public, installed="2026.11.20")["version"], "2026.12.1")

    def test_a_tv_box_update_goes_to_the_tv_boxes_repository(self):
        self.publish(kind="tvbox", yes=True)
        self.assertEqual(self.release_call()[2:5], ["v2026.12.1", "--repo", "seafire220/update-repo-tv"])

    def test_a_draft_first_and_nothing_without_a_yes(self):
        self.publish(draft=True)
        call = self.release_call()
        self.assertIn("--draft", call)
        self.assertNotIn("--latest", call)
        os.remove(self.log)
        self.assertIsNone(self.publish(answer="n"))
        self.assertIsNone(self.release_call(), "not published without a yes")

    def test_a_run_with_several_updates_asks_which(self):
        with self.assertRaisesRegex(self.shop.tool.ReleaseError, "--artifact"):
            self.publish(yes=True, artifacts="companion-2026.12.1-unsigned companion-2026.12.1-system-unsigned")


class CommandLineTest(unittest.TestCase):
    """The installer's edits of the kernel's command line (a Pi's cmdline.txt, a TV box's uEnv.txt)."""

    def test_the_trigger_goes_in_and_comes_out_leaving_the_rest_as_it_was(self):
        installer = __import__("test_updates").load_installer()
        pi = "console=serial0,115200 console=tty1 root=PARTUUID=27b94958-02 rootfstype=ext4 rootwait quiet ro\n"
        text, panic = installer.edit_command_line(pi, add="data")
        self.assertTrue(panic)
        self.assertTrue(text.endswith(" ro companion.system_update=data panic=10\n"))
        back, _ = installer.edit_command_line(text, drop_panic=True)
        self.assertEqual(back, pi)
        uenv = ("LINUX=/zImage\nINITRD=/uInitrd\nFDT=/dtb/amlogic/x.dtb\n"
                "APPEND=root=UUID=9b4f rootflags=data=writeback rw rootwait console=tty0 panic=5\n")
        text, panic = installer.edit_command_line(uenv, add="root", uenv=True)
        self.assertFalse(panic, "a panic= setting of its own is kept")
        self.assertIn("APPEND=root=UUID=9b4f rootflags=data=writeback rw rootwait console=tty0 panic=5 "
                      "companion.system_update=root\n", text)
        self.assertEqual(installer.edit_command_line(text, uenv=True)[0], uenv)
        with self.assertRaises(ValueError):
            installer.edit_command_line("console=tty1 quiet\n", add="root")       # no root=: left alone


if __name__ == "__main__":
    unittest.main()
