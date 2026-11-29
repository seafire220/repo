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
    write(os.path.join(root, "etc", "passwd"), "root:x:0:0::/root:/bin/sh\ncompanion:x:999:999::/var/lib/companion:/usr/sbin/nologin\n")
    write(os.path.join(root, "etc", "fstab"), "UUID=1234 / ext4 defaults 0 1\nLABEL=BOOT /boot vfat defaults 0 2\n")
    write(os.path.join(root, "etc", "machine-id"), "0123456789abcdef0123456789abcdef\n")
    write(os.path.join(root, "etc", "NetworkManager", "system-connections", "Home.nmconnection"), "[wifi]\nssid=Home\n", 0o600)
    write(os.path.join(root, "etc", "companion", "steps-done"), "0001-first.sh\n")
    write(os.path.join(root, "usr", "lib", "modules", "6.1-old", "kernel", "driver.ko"), "old kernel's driver")
    write(os.path.join(root, "usr", "bin", "old-tool"), "#!/bin/sh\n", 0o755)
    write(os.path.join(root, "opt", "companion", "core", "companion", "VERSION"), "2026.11.20\n")
    os.makedirs(os.path.join(root, "boot"))
    os.symlink("usr/bin", os.path.join(root, "bin"))
    write(os.path.join(root, "var", "lib", "companion", "memory.db"), "the character's memories", owner=999)
    write(os.path.join(root, "var", "lib", "companion", "characters", "mine.json"), "{}", owner=999)


def make_new_tree(tree):
    """A new system as an image has it: its own names for things, an empty data folder, its own kernel."""
    write(os.path.join(tree, "etc", "hostname"), "image\n")
    write(os.path.join(tree, "etc", "default", "companion"), "#COMPANION_TOUCH=on\n")
    write(os.path.join(tree, "etc", "passwd"), "root:x:0:0::/root:/bin/sh\ncompanion:x:990:990::/var/lib/companion:/usr/sbin/nologin\n")
    write(os.path.join(tree, "etc", "fstab"), "UUID=9999 / ext4 defaults 0 1\n")
    write(os.path.join(tree, "etc", "companion", "steps-done"), "0001-first.sh\n0002-second.sh\n")
    write(os.path.join(tree, "usr", "lib", "modules", "6.6-new", "kernel", "driver.ko"), "new kernel's driver")
    write(os.path.join(tree, "usr", "bin", "new-tool"), "#!/bin/sh\n", 0o755)
    write(os.path.join(tree, "opt", "companion", "core", "companion", "VERSION"), "2026.12.5\n")
    os.makedirs(os.path.join(tree, "var", "lib", "companion"))
    os.makedirs(os.path.join(tree, "boot"))
    os.symlink("usr/bin", os.path.join(tree, "bin"))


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
        self.assertEqual(read(self.here("var", "lib", "companion", "memory.db")), "the character's memories")
        self.assertEqual(read(self.here("var", "lib", "companion", "made-on-trial.txt")), "kept",
                         "what the device saved on trial is kept too")
        if ROOT_USER:
            for name in ("memory.db", "made-on-trial.txt"):
                self.assertEqual(os.stat(self.here("var", "lib", "companion", name)).st_uid, 999, name)
        self.su.start()
        self.assertEqual(self.su.state()["STATE"], "restored", "finished: later starts leave it alone")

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


if __name__ == "__main__":
    unittest.main()
