#!/usr/bin/env python3
"""Check an image's start-up system can do whole-system updates (docs/32-updates.md, "Whole-system updates").

    sudo python3 device/system-update/check-startup.py START_UP_SYSTEM [--data]
    python3 device/system-update/check-startup.py START_UP_SYSTEM --contents

START_UP_SYSTEM is the start-up system from a card's boot partition (a Pi's initramfs_2712 or initramfs8, a
TV box's uInitrd); device/check-image.sh and tvbox/check-image.sh copy it out and run this. It is unpacked
and its own programs (busybox, or klibc on a TV box) run its own copy of the whole-system updater in its real
form, under ARM64 emulation on a PC, against two small stand-in partitions on loop devices: a stand-in old
system with a waiting update of a stand-in new one, and (with --data, as on a Pi with power-cut protection)
a data partition labelled companion-data holding the update and the device's data. Each start is the
start-up system's local-premount step with a made-up kernel command line.

--contents only looks inside (no emulation, no root): the updater, the tools it brings, and its step in the
start-up order are there. --script FILE runs FILE in place of the start-up system's own copy of the updater
(device/system-update/companion-system-update, to try a change without building an image).

Otherwise it checks: the first start puts the new system in, keeping the device's own files and data and the running
kernel's drivers, and leaves the guard for the new system's start; three more starts without the new system
saying it works put the old system back; and an ordinary start (no trigger) does nothing. Needs root, loop
devices, mkfs.ext4, GNU tar, xz, cpio, and zstd for a Pi's start-up system. Exit status 0 means every check
passed.
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

HOST_KERNEL = os.uname().release


def run(*args, check=True, **kw):
    return subprocess.run(list(args), check=check, capture_output=True, text=True, **kw)


def write(path, text="", mode=0o644, owner=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, mode)
    if owner is not None:
        os.chown(path, owner, owner)


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def link(*path):
    """Where a link points, or None if it is not a link."""
    try:
        return os.readlink(os.path.join(*path))
    except OSError:
        return None


def _cpio_end(data, pos):
    """Where an uncompressed cpio archive (newc) starting at `pos` ends."""
    while True:
        head = data[pos:pos + 110]
        if head[:6] not in (b"070701", b"070702"):
            raise SystemExit("the start-up system is not laid out as one")
        size, name_size = int(head[54:62], 16), int(head[94:102], 16)
        name = data[pos + 110:pos + 110 + name_size - 1]
        pos = (pos + 110 + name_size + 3) & ~3
        pos = (pos + size + 3) & ~3
        if name == b"TRAILER!!!":
            return pos


def unpack(startup, folder):
    """The start-up system's files into `folder`, as the kernel unpacks them: one or more archives in a row,
    each uncompressed or compressed (zstd, gzip, xz); a TV box's uInitrd has u-boot's 64-byte header first."""
    os.makedirs(folder, exist_ok=True)
    with open(startup, "rb") as f:
        data = f.read()
    pos = 64 if data[:4] == b"\x27\x05\x19\x56" else 0
    readers = {b"\x28\xb5\x2f\xfd": ["zstd", "-dcq"], b"\x1f\x8b": ["gzip", "-dc"], b"\xfd7zX": ["xz", "-dc"]}
    while pos < len(data):
        if data[pos:pos + 1] == b"\0":                 # padding between archives
            pos += 1
            continue
        if data[pos:pos + 6] in (b"070701", b"070702"):
            end = _cpio_end(data, pos)
            subprocess.run(["cpio", "-idmu", "--quiet", "--no-absolute-filenames"], input=data[pos:end], cwd=folder,
                           check=True)
            pos = end
            continue
        reader = next((r for magic, r in readers.items() if data[pos:pos + len(magic)] == magic), None)
        if not reader:
            raise SystemExit("the start-up system %s has a part this cannot read" % startup)
        plain = subprocess.run(reader, input=data[pos:], capture_output=True).stdout
        subprocess.run(["cpio", "-idmu", "--quiet", "--no-absolute-filenames"], input=plain, cwd=folder, check=True)
        break                                         # a compressed archive runs to the end of the file
    if not os.path.isfile(os.path.join(folder, "companion", "system-update")):
        raise SystemExit("the start-up system %s has no whole-system updater in it" % startup)
    return folder


def old_system(root, data_partition):
    write(os.path.join(root, "etc", "hostname"), "my-device\n")
    write(os.path.join(root, "etc", "default", "companion"), "COMPANION_TOUCH=on\n")
    write(os.path.join(root, "etc", "passwd"),
          "root:x:0:0::/root:/bin/sh\ncompanion:x:999:999::/var/lib/companion:/usr/sbin/nologin\n")
    write(os.path.join(root, "etc", "machine-id"), "0123456789abcdef0123456789abcdef\n")
    if data_partition:
        write(os.path.join(root, "etc", "fstab"), "PARTUUID=1-02 / ext4 defaults,ro 0 1\n"
              "LABEL=companion-data /data ext4 defaults,nofail 0 2\n/data/companion /var/lib/companion none bind 0 0\n")
        os.makedirs(os.path.join(root, "var", "lib", "companion"))
    else:
        write(os.path.join(root, "etc", "fstab"), "UUID=1234 / ext4 defaults 0 1\nLABEL=BOOT /boot vfat defaults 0 2\n")
        write(os.path.join(root, "var", "lib", "companion", "memory.db"), "the character's memories", owner=999)
    write(os.path.join(root, "usr", "lib", "modules", HOST_KERNEL, "driver.ko"), "the running kernel's driver")
    write(os.path.join(root, "usr", "bin", "old-tool"), "#!/bin/sh\n", 0o755)
    write(os.path.join(root, "opt", "companion", "core", "companion", "VERSION"), "2026.11.20\n")
    os.makedirs(os.path.join(root, "boot"))
    system_links(root, "Australia/Sydney")


def system_links(root, zone):
    """What every Debian system has: something to start (without it, a failed update waits on a message
    rather than restarting), etc/mtab, a link into /proc (as the start-up system's own etc/mtab also is), and
    the time zone, a link the device keeps as its own."""
    write(os.path.join(root, "sbin", "init"), "#!/bin/sh\n", 0o755)
    os.symlink("../proc/self/mounts", os.path.join(root, "etc", "mtab"))
    os.symlink("/usr/share/zoneinfo/" + zone, os.path.join(root, "etc", "localtime"))


def new_tree(tree):
    write(os.path.join(tree, "etc", "hostname"), "image\n")
    write(os.path.join(tree, "etc", "default", "companion"), "#COMPANION_TOUCH=on\n")
    write(os.path.join(tree, "etc", "passwd"),
          "root:x:0:0::/root:/bin/sh\ncompanion:x:990:990::/var/lib/companion:/usr/sbin/nologin\n")
    write(os.path.join(tree, "etc", "fstab"), "UUID=9999 / ext4 defaults 0 1\n")
    write(os.path.join(tree, "usr", "lib", "modules", "6.6-new", "driver.ko"), "the new kernel's driver")
    write(os.path.join(tree, "usr", "bin", "new-tool"), "#!/bin/sh\n", 0o755)
    write(os.path.join(tree, "opt", "companion", "core", "companion", "VERSION"), "2026.12.5\n")
    os.makedirs(os.path.join(tree, "var", "lib", "companion"))
    os.makedirs(os.path.join(tree, "boot"))
    system_links(tree, "Etc/UTC")


def bundle(store, tree, work):
    packed = os.path.join(work, "system.tar.xz")
    with open(packed, "wb") as f:
        tar = subprocess.Popen(["tar", "--numeric-owner", "--xattrs", "--xattrs-include=*", "--acls", "-C", tree,
                                "-cf", "-", "."], stdout=subprocess.PIPE)
        subprocess.run(["xz", "-T0", "-1"], stdin=tar.stdout, stdout=f, check=True)
        tar.stdout.close()
        tar.wait()
    with open(packed, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    name = "system-2026.12.5.update"
    with tarfile.open(os.path.join(store, name), "w:") as t:
        for member, data in (("manifest.json", json.dumps({"kind": "system"}).encode()), ("manifest.sig", b"-")):
            info = tarfile.TarInfo(member)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        t.add(packed, "system.tar.xz")
    os.remove(packed)
    write(os.path.join(store, "state"), "STATE=staged\nVERSION=2026.12.5\nBUNDLE=%s\nSHA256=%s\nATTEMPTS=0\nRESTORES=0\n" % (
        name, digest), 0o600)


class Check:
    def __init__(self, startup, data_partition, script=None):
        self.data_partition = data_partition
        self.work = tempfile.mkdtemp(prefix="companion-startup-")
        self.loops, self.mounted, self.failed = [], [], 0
        self.initramfs = unpack(startup, os.path.join(self.work, "startup"))
        if script:
            shutil.copyfile(script, os.path.join(self.initramfs, "companion", "system-update"))
            os.chmod(os.path.join(self.initramfs, "companion", "system-update"), 0o755)
        self.where = "data" if data_partition else "root"

    def partition(self, name, size_mb, label=None):
        image = os.path.join(self.work, name)
        run("truncate", "-s", "%dM" % size_mb, image)
        run("mkfs.ext4", "-q", *(["-L", label] if label else []), image)
        loop = run("losetup", "-f", "--show", image).stdout.strip()
        self.loops.append(loop)
        return loop

    def mount(self, device):
        point = tempfile.mkdtemp(dir=self.work)
        run("mount", device, point)
        self.mounted.append(point)
        return point

    def unmount(self, point):
        run("umount", point)
        self.mounted.remove(point)

    def start(self, cmdline):
        """One start: the start-up system's local-premount step, run as its init runs it."""
        u = self.initramfs
        write(os.path.join(self.work, "cmdline"), cmdline + "\n")
        for sub in ("proc", "sys", "dev", "run"):
            os.makedirs(os.path.join(u, sub), exist_ok=True)
        mounts = [("-t", "proc", "proc", "proc"), ("--bind", os.path.join(self.work, "cmdline"), "proc/cmdline"),
                  ("-t", "sysfs", "sysfs", "sys"), ("--bind", "/dev", "dev"), ("-t", "tmpfs", "tmpfs", "run")]
        done = []
        try:
            for spec in mounts:
                run("mount", *spec[:-1], os.path.join(u, spec[-1]))
                done.append(os.path.join(u, spec[-1]))
            result = run("chroot", u, "/bin/sh", "-c", "export ROOT=%s quiet=y PATH=/sbin:/usr/sbin:/bin:/usr/bin; "
                         "/scripts/local-premount/companion-system-update" % self.root, check=False, timeout=900)
            units = os.path.join(u, "run", "systemd", "system")
            guard = read(os.path.join(units, "companion-trial-guard.service")) or ""
            return result.returncode, guard
        finally:
            for point in reversed(done):
                run("umount", point, check=False)

    def state(self):
        point = self.mount(self.store_device)
        try:
            text = read(os.path.join(point, self.store_path, "state")) or ""
            return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        finally:
            self.unmount(point)

    def check(self, what, ok):
        print("%-62s %s" % (what, "ok" if ok else "FAILED"))
        if not ok:
            self.failed += 1

    def go(self):
        if self.data_partition:
            # The start-up updater finds the data partition by its name, so it must be the only one.
            others = run("blkid", "-c", "/dev/null", "-t", "LABEL=companion-data", "-o", "device", check=False).stdout.split()
            if others:
                raise SystemExit("another partition labelled companion-data is attached (%s): detach it first, and run "
                                 "one --data check at a time" % ", ".join(others))
        self.root = self.partition("root.img", 160)
        data = self.partition("data.img", 96, "companion-data") if self.data_partition else None
        root = self.mount(self.root)
        old_system(root, self.data_partition)
        tree = os.path.join(self.work, "tree")
        new_tree(tree)
        if self.data_partition:
            data_point = self.mount(data)
            store = os.path.join(data_point, "system-update")
            write(os.path.join(data_point, "companion", "memory.db"), "the character's memories", owner=999)
            self.store_device, self.store_path = data, "system-update"
        else:
            store = os.path.join(root, ".companion-system-update")
            self.store_device, self.store_path = self.root, ".companion-system-update"
        os.makedirs(store, mode=0o700)
        os.chmod(store, 0o700)
        bundle(store, tree, self.work)
        for point in list(self.mounted):
            self.unmount(point)

        trigger = "console=tty1 root=%s rootwait quiet companion.system_update=%s panic=10" % (self.root, self.where)
        code, guard = self.start(trigger)
        state = self.state()
        self.check("the first start ran the updater", code == 0)
        self.check("the new system is in, on trial (start 1 of 3)", (state.get("STATE"), state.get("ATTEMPTS")) == ("trial", "1"))
        root = self.mount(self.root)
        self.check("its files replaced the old system's", os.path.isfile(os.path.join(root, "usr", "bin", "new-tool")) and
                   not os.path.exists(os.path.join(root, "usr", "bin", "old-tool")))
        self.check("the device's own files kept (name, touch switch, identity, time zone)",
                   read(os.path.join(root, "etc", "hostname")) == "my-device\n" and
                   read(os.path.join(root, "etc", "default", "companion")) == "COMPANION_TOUCH=on\n" and
                   read(os.path.join(root, "etc", "machine-id")) == "0123456789abcdef0123456789abcdef\n" and
                   link(root, "etc", "localtime") == "/usr/share/zoneinfo/Australia/Sydney")
        self.check("links into /proc put in as links (etc/mtab)", link(root, "etc", "mtab") == "../proc/self/mounts")
        self.check("the running kernel's drivers kept",
                   os.path.isfile(os.path.join(root, "usr", "lib", "modules", HOST_KERNEL, "driver.ko")))
        self.check("the mount points its partitions need are there",
                   all(os.path.isdir(os.path.join(root, d)) for d in ("proc", "sys", "dev", "run", "tmp")) and
                   (not self.data_partition or os.path.isdir(os.path.join(root, "data"))))
        if not self.data_partition:
            memory = os.path.join(root, "var", "lib", "companion", "memory.db")
            self.check("the device's data kept, given to the new system's service user",
                       read(memory) == "the character's memories" and os.stat(memory).st_uid == 990)
        self.unmount(root)
        if self.data_partition:
            point = self.mount(data)
            memory = os.path.join(point, "companion", "memory.db")
            self.check("the data partition kept, given to the new system's service user",
                       read(memory) == "the character's memories" and os.stat(memory).st_uid == 990)
            self.unmount(point)
        self.check("the new system's start is guarded (it starts again if it does not answer)",
                   "STATE=trial" in guard and "reboot" in guard)
        for attempt in (2, 3, 4):
            self.start(trigger)
        state = self.state()
        self.check("three more starts without an answer put the old system back", state.get("STATE") == "restored")
        root = self.mount(self.root)
        self.check("the old system is back as it was", os.path.isfile(os.path.join(root, "usr", "bin", "old-tool")) and
                   not os.path.exists(os.path.join(root, "usr", "bin", "new-tool")) and
                   read(os.path.join(root, "opt", "companion", "core", "companion", "VERSION")) == "2026.11.20\n" and
                   read(os.path.join(root, "etc", "hostname")) == "my-device\n" and
                   link(root, "etc", "mtab") == "../proc/self/mounts" and
                   link(root, "etc", "localtime") == "/usr/share/zoneinfo/Australia/Sydney")
        self.unmount(root)
        code, guard = self.start("console=tty1 root=%s rootwait quiet" % self.root)
        self.check("an ordinary start (no trigger) does nothing", code == 0 and not guard and self.state() == state)
        return self.failed

    def close(self):
        for point in list(self.mounted):
            run("umount", point, check=False)
        for loop in self.loops:
            run("losetup", "-d", loop, check=False)
        shutil.rmtree(self.work, ignore_errors=True)


TOOLS = ("tar", "xz", "sha256sum", "find", "rm", "mv", "mkdir", "cat", "touch", "stat", "sync", "chown", "chgrp")


def contents(startup):
    """Whether the start-up system carries the updater, its tools and its step (returns what is missing)."""
    folder = tempfile.mkdtemp(prefix="companion-startup-")
    try:
        unpack(startup, folder)
        missing = ["companion/bin/%s" % tool for tool in TOOLS
                   if not os.path.isfile(os.path.join(folder, "companion", "bin", tool))]
        order = read(os.path.join(folder, "scripts", "local-premount", "ORDER")) or ""
        if "/scripts/local-premount/companion-system-update" not in order:
            missing.append("its step in scripts/local-premount/ORDER")
        return missing
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("startup", help="the start-up system's file (initramfs_2712, initramfs8, uInitrd)")
    parser.add_argument("--data", action="store_true", help="the device keeps its data on a data partition (a Pi)")
    parser.add_argument("--contents", action="store_true", help="only look inside it")
    parser.add_argument("--script", help="run this updater in place of the start-up system's own copy")
    args = parser.parse_args()
    if args.contents:
        try:
            missing = contents(args.startup)
        except (SystemExit, subprocess.CalledProcessError, OSError) as error:
            print("%s: %s" % (os.path.basename(args.startup), error))
            return 1
        print("%s: %s" % (os.path.basename(args.startup), "carries the whole-system updater" if not missing else
                          "lacks " + ", ".join(missing)))
        return 1 if missing else 0
    if os.geteuid() != 0:
        raise SystemExit("run this with sudo")
    check = Check(args.startup, args.data, args.script)
    try:
        failed = check.go()
    finally:
        check.close()
    print("%s: %s" % (os.path.basename(args.startup), "every check passed" if not failed else "%d failed" % failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
