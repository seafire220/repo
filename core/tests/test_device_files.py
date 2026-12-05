"""The device's own files: the USB connection to a computer, and how updates install system files."""
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from companion.device import usb_status  # noqa: E402

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
GADGET = os.path.join(REPO, "device", "usb", "companion-usb-gadget")


def run_gadget(folder, mode="ncm", udc="fe980000.usb", serial="10000000abcd1234"):
    """The gadget program against stand-in folders for configfs and the board's USB controller."""
    udcs = os.path.join(folder, "udc")
    os.makedirs(udcs, exist_ok=True)
    if udc:
        open(os.path.join(udcs, udc), "w").close()
    with open(os.path.join(folder, "serial"), "w") as f:
        f.write(serial + "\0")
    env = dict(os.environ, COMPANION_USB=mode, COMPANION_GADGET=os.path.join(folder, "gadget"),
               COMPANION_UDC_DIR=udcs, COMPANION_SERIAL_FILE=os.path.join(folder, "serial"))
    return subprocess.run(["bash", GADGET], env=env, capture_output=True, text=True, timeout=30)


def read(*parts):
    with open(os.path.join(*parts)) as f:
        return f.read().strip()


class UsbGadgetTest(unittest.TestCase):
    def test_the_board_shows_itself_as_a_network_adapter_with_the_same_addresses_each_time(self):
        with tempfile.TemporaryDirectory() as d:
            done = run_gadget(d)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("10.12.194.1", done.stdout)
            g = os.path.join(d, "gadget")
            self.assertEqual(read(g, "UDC"), "fe980000.usb", "switched on, on the board's controller")
            self.assertEqual(read(g, "idVendor"), "0x1d6b")
            self.assertEqual(read(g, "strings", "0x409", "serialnumber"), "10000000abcd1234")
            self.assertTrue(os.path.islink(os.path.join(g, "configs", "c.1", "ncm.usb0")))
            host = read(g, "functions", "ncm.usb0", "host_addr")
            device = read(g, "functions", "ncm.usb0", "dev_addr")
            self.assertRegex(host, r"^02(:[0-9a-f]{2}){5}$")
            self.assertEqual(host[3:], device[3:], "both from the serial number")
            with tempfile.TemporaryDirectory() as d2:
                run_gadget(d2)
                self.assertEqual(read(d2, "gadget", "functions", "ncm.usb0", "host_addr"), host, "the same every time")
            again = run_gadget(d)
            self.assertEqual(again.returncode, 0)
            self.assertIn("already set up", again.stdout)

    def test_off_or_without_a_usb_device_port_it_does_nothing(self):
        for mode, udc, says in (("off", "fe980000.usb", "switched off"), ("ncm", "", "no USB device port"),
                                ("bluetooth", "fe980000.usb", "must be")):
            with tempfile.TemporaryDirectory() as d:
                done = run_gadget(d, mode=mode, udc=udc)
                self.assertEqual(done.returncode, 0, "it never stops the device starting")
                self.assertIn(says, done.stdout + done.stderr)
                self.assertFalse(os.path.exists(os.path.join(d, "gadget", "UDC")))

    def test_other_kinds_for_other_computers(self):
        for mode in ("ecm", "rndis"):
            with tempfile.TemporaryDirectory() as d:
                self.assertEqual(run_gadget(d, mode=mode).returncode, 0)
                self.assertTrue(os.path.islink(os.path.join(d, "gadget", "configs", "c.1", mode + ".usb0")))

    def test_the_status_says_when_a_computer_is_connected(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(usb_status(os.path.join(d, "usb0")), {"available": False})
            os.makedirs(os.path.join(d, "usb0"))
            self.assertFalse(usb_status(os.path.join(d, "usb0"))["connected"], "a link that is down")
            with open(os.path.join(d, "usb0", "carrier"), "w") as f:
                f.write("1\n")
            self.assertEqual(usb_status(os.path.join(d, "usb0")),
                             {"available": True, "connected": True, "address": "http://10.12.194.1"})


class SystemFilesTest(unittest.TestCase):
    def test_updates_install_the_new_system_files_networkmanagers_readable_by_root_only(self):
        with tempfile.TemporaryDirectory() as d:
            os.environ["COMPANION_ETC"] = os.path.join(d, "root")
            os.environ["COMPANION_APP"] = os.path.join(d, "opt")
            try:
                spec = importlib.util.spec_from_file_location(
                    "updater_under_test", os.path.join(REPO, "device", "updater", "companion-update.py"))
                updater = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(updater)
            finally:
                del os.environ["COMPANION_ETC"], os.environ["COMPANION_APP"]
            release = os.path.join(d, "release")
            os.makedirs(os.path.join(release, "system"))
            for name, source in (("companion-usb.nmconnection", "device/config/companion-usb.nmconnection"),
                                 ("companion-usb.service", "device/systemd/companion-usb.service"),
                                 ("99-companion-backlight.rules", "device/config/99-companion-backlight.rules")):
                with open(os.path.join(REPO, source), "rb") as src, open(os.path.join(release, "system", name), "wb") as dst:
                    dst.write(src.read())
            updater.install_system_files(release)
            nm = os.path.join(d, "root", "usr", "lib", "NetworkManager", "system-connections", "companion-usb.nmconnection")
            self.assertEqual(stat.S_IMODE(os.stat(nm).st_mode), 0o600)
            unit = os.path.join(d, "root", "etc", "systemd", "system", "companion-usb.service")
            self.assertEqual(stat.S_IMODE(os.stat(unit).st_mode), 0o644)
            self.assertTrue(os.path.isfile(os.path.join(d, "root", "etc", "udev", "rules.d", "99-companion-backlight.rules")))

    def test_the_release_tool_and_the_updater_agree_on_the_system_files(self):
        spec = importlib.util.spec_from_file_location("release_tool_check", os.path.join(REPO, "device", "release.py"))
        release = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        spec = importlib.util.spec_from_file_location("updater_check", os.path.join(REPO, "device", "updater", "companion-update.py"))
        updater = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(updater)
        # The updater and its start-up part (whole-system updates) have places of their own.
        how = "how system files are listed, step by step: ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md"
        self.assertEqual(set(release.SYSTEM_FILES) - {"companion-update.py", "companion-system-update"},
                         set(updater.SYSTEM_FILES) | set(updater.STARTUP_FILES), how)
        self.assertEqual(set(release.TVBOX_FILES), set(updater.TVBOX_FILES), how)
        for source in release.SYSTEM_FILES.values():
            self.assertTrue(os.path.isfile(os.path.join(REPO, source)), "%s is gone (%s)" % (source, how))

    # Files in device/ and tvbox/ that go on a device but that updates do not carry, on purpose, and why. To change
    # one of these settings on devices already sold, give an update a one-off step (device/steps/, docs/32-updates.md).
    NOT_IN_UPDATES = {
        "device/config/boot-config.txt": "added to the Pi's boot settings once, when the card is made",
        "device/config/default-companion": "the device's own settings file, which updates never touch",
        "device/config/journald.conf": "a system setting made once, when the card is made",
        "device/config/system.conf": "a system setting made once, when the card is made",
        "device/config/pam-companion-stage": "a system setting made once, when the card is made",
        "device/readonly/journald-readonly.conf": "power-cut protection's journal setting, made with the card",
        "tvbox/config/weston.ini": "the box's screen settings, which updates never touch",
        "tvbox/config/companion-tvbox.default": "added once to the device's own settings file, which updates never touch",
        "tvbox/config/90-companion-networkmanager.yaml": "a system setting made once, when the card is made",
    }
    # Files (or whole folders, ending /) in device/ and tvbox/ that never go on a device, and what they are.
    # Documents (.md) are never on one either.
    NEVER_ON_A_DEVICE = {
        "device/build-image.sh": "makes the Pi's card image, on GitHub",
        "device/check-image.sh": "checks a Pi card image",
        "device/install.sh": "puts the software on a new card, while its image is made",
        "device/ed25519.py": "signing, for the release tool",
        "device/fetch-sources.py": "collects the operating system's source code for an image's release",
        "device/os-packages.sh": "works out an update's operating-system packages, on GitHub",
        "device/release.py": "the release tool, on GitHub and the owner's computer",
        "device/release-draft.sh": "card-image builds' releases, on GitHub",
        "device/release-desk/": "the release desk, on the owner's computer",
        "device/steps/": "one-off steps: updates carry every .sh in it by themselves",
        "device/try-on-a-computer.sh": "runs the device's software on a computer",
        "device/update.sh": "for development: a device updated from a copy of the project over SSH",
        "device/system-update/check-startup.py": "checks the start-up updater, on a computer",
        "tvbox/boards.tsv": "the boxes' list, for making their card images",
        "tvbox/build-image.sh": "makes a TV box card image, on GitHub",
        "tvbox/check-image.sh": "checks a TV box card image",
        "tvbox/install.sh": "puts the box's parts on a new card, while its image is made",
        "tvbox/button-board/": "the USB button board's own program, put on the board itself",
    }

    def test_every_file_for_the_device_goes_with_the_updates_or_is_set_once_on_purpose(self):
        """A new service, helper or setting anywhere in device/ or tvbox/, in a folder of its own or not, reaches
        devices already sold only if updates carry it, so none can be forgotten: each file there is on the release
        tool's lists, or here (set once with a new card, or never on a device), with the reason."""
        spec = importlib.util.spec_from_file_location("release_tool_lists", os.path.join(REPO, "device", "release.py"))
        release = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        carried = set(release.SYSTEM_FILES.values()) | set(release.TVBOX_FILES.values()) | set(release.PROGRAMS)
        carried |= {os.path.relpath(path, REPO).replace(os.sep, "/")
                    for path in [release.PUBLIC_KEY] + [kind["address"] for kind in release.KINDS.values()]}
        folders = tuple(p for p in self.NEVER_ON_A_DEVICE if p.endswith("/"))
        forgotten, seen = [], set()
        for top in ("device", "tvbox"):
            for root, dirs, files in os.walk(os.path.join(REPO, top)):
                dirs[:] = sorted(d for d in dirs if d != "__pycache__" and not d.startswith("."))
                for name in sorted(files):
                    path = os.path.relpath(os.path.join(root, name), REPO).replace(os.sep, "/")
                    seen.add(path)
                    if name.startswith(".") or name.endswith((".md", ".pyc")) or path.startswith(folders):
                        continue
                    if path not in carried and path not in self.NOT_IN_UPDATES and path not in self.NEVER_ON_A_DEVICE:
                        forgotten.append(path)
        self.assertEqual(forgotten, [], "updates do not carry these, so devices already sold would never get them. "
                         "Add each to device/release.py (SYSTEM_FILES for both kinds of device, TVBOX_FILES for TV "
                         "boxes only) and to where the updater puts it (device/updater/companion-update.py); or, if "
                         "it is set once when a card is made, or never goes on a device, to NOT_IN_UPDATES or "
                         "NEVER_ON_A_DEVICE in this test, with the reason. How, step by step: "
                         "ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md")
        for path in list(self.NOT_IN_UPDATES) + [p for p in self.NEVER_ON_A_DEVICE if not p.endswith("/")]:
            self.assertIn(path, seen, "%s is gone: take it off this test's lists" % path)
            self.assertNotIn(path, carried, "%s is carried by updates after all: take it off this test's lists" % path)
        for path in folders:
            self.assertTrue(os.path.isdir(os.path.join(REPO, path)), "%s is gone: take it off this test's lists" % path)

    def test_new_cards_get_every_file_the_updates_carry(self):
        """The card installers put each file the updates carry on new cards too: the Pi's names each at least once
        (the card's first version folder), the box's each twice (its place, and that folder)."""
        spec = importlib.util.spec_from_file_location("release_tool_cards", os.path.join(REPO, "device", "release.py"))
        release = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        with open(os.path.join(REPO, "device", "install.sh"), encoding="utf-8") as f:
            pi = f.read()
        with open(os.path.join(REPO, "tvbox", "install.sh"), encoding="utf-8") as f:
            box = f.read()
        missing = [source for source in list(release.SYSTEM_FILES.values()) + list(release.PROGRAMS)
                   if pi.count('"$REPO/%s"' % source) < 1]
        missing += [source for source in release.TVBOX_FILES.values()
                    if box.count('"$HERE/%s"' % source.split("/", 1)[1]) < 2]
        self.assertEqual(missing, [], "the card installers do not put these on new cards (device/install.sh: in the "
                         "card's first version folder, and its place; tvbox/install.sh: in its place, and in "
                         "\"$RELEASE/system/tvbox/\"). How, step by step: ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md")




class SystemFilesFollowTheVersionTest(unittest.TestCase):
    """The system's files are always the running version's own: its files go in, those the version before had and
    it does not are taken away (a service stopped and switched off first), and services new in it are switched on.
    Going back does the reverse. Nothing piles up from update to update."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.dir.name, "root")
        self.calls = os.path.join(self.dir.name, "systemctl.log")
        systemctl = os.path.join(self.dir.name, "systemctl")
        with open(systemctl, "w") as f:
            f.write('#!/bin/sh\necho "$@" >> %s\n' % self.calls)
        os.chmod(systemctl, 0o755)
        with unittest.mock.patch.dict(os.environ, {"COMPANION_ETC": self.root, "COMPANION_SYSTEMCTL": systemctl,
                                                   "COMPANION_APP": os.path.join(self.dir.name, "opt")}):
            spec = importlib.util.spec_from_file_location(
                "updater_follows", os.path.join(REPO, "device", "updater", "companion-update.py"))
            self.updater = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.updater)

    def tearDown(self):
        self.dir.cleanup()

    def version(self, name, files, listed=True):
        """A version's folder whose system folder holds `files` ({source: (place, mode, switched on)}), listed in
        its files.json unless `listed` is False."""
        release = os.path.join(self.dir.name, "opt", "releases", name)
        os.makedirs(os.path.join(release, "system", "tvbox"))
        entries = []
        for source, (path, mode, enable) in files.items():
            with open(os.path.join(release, "system", source), "w") as f:
                f.write("%s of version %s\n" % (source, name))
            entries.append(dict({"source": source, "path": path, "mode": mode}, **({"enable": True} if enable else {})))
        if listed:
            with open(os.path.join(release, "system", "files.json"), "w") as f:
                json.dump({"format": 1, "files": entries}, f)
        return release

    def at(self, path):
        return os.path.join(self.root, path)

    def calls_made(self):
        """What systemctl was asked since the last look."""
        if not os.path.isfile(self.calls):
            return []
        with open(self.calls) as f:
            calls = f.read().splitlines()
        os.remove(self.calls)
        return calls

    def test_a_file_the_next_version_does_not_have_is_taken_away_and_comes_back_going_back(self):
        unit = "etc/systemd/system/"
        one = self.version("1", {"companion-core.service": (unit + "companion-core.service", 0o644, True),
                                 "companion-old.service": (unit + "companion-old.service", 0o644, True),
                                 "50-companion-old.rules": ("etc/udev/rules.d/50-companion-old.rules", 0o644, False)})
        two = self.version("2", {"companion-core.service": (unit + "companion-core.service", 0o644, True),
                                 "companion-new.service": (unit + "companion-new.service", 0o644, True)})
        self.updater.install_system_files(one)                     # the card's first version
        self.assertTrue(os.path.isfile(self.at(unit + "companion-old.service")))
        self.assertEqual(self.calls_made(), ["daemon-reload"], "a first version switches nothing on: its card did")

        self.updater.install_system_files(two, one)                # an update
        self.assertFalse(os.path.exists(self.at(unit + "companion-old.service")))
        self.assertFalse(os.path.exists(self.at("etc/udev/rules.d/50-companion-old.rules")))
        self.assertTrue(os.path.isfile(self.at(unit + "companion-new.service")))
        self.assertEqual(self.calls_made(), ["disable --now companion-old.service", "daemon-reload",
                                             "enable --now companion-new.service"])

        self.updater.install_system_files(one, two)                # going back
        self.assertTrue(os.path.isfile(self.at(unit + "companion-old.service")))
        self.assertTrue(os.path.isfile(self.at("etc/udev/rules.d/50-companion-old.rules")))
        self.assertFalse(os.path.exists(self.at(unit + "companion-new.service")))
        self.assertEqual(self.calls_made(), ["disable --now companion-new.service", "daemon-reload",
                                             "enable --now companion-old.service"])
        with open(self.at(unit + "companion-core.service")) as f:
            self.assertEqual(f.read(), "companion-core.service of version 1\n", "the files both have: the running one's")

    def test_a_service_both_versions_have_is_left_as_it_is(self):
        usb = {"companion-usb.service": ("etc/systemd/system/companion-usb.service", 0o644, True)}
        one, two = self.version("1", usb), self.version("2", usb)
        self.updater.install_system_files(one)
        self.calls_made()
        self.updater.install_system_files(two, one)
        self.assertEqual(self.calls_made(), ["daemon-reload"], "a TV box keeps the USB connection's services off")

    def test_the_updaters_own_services_and_other_places_are_never_taken_away(self):
        unit = "etc/systemd/system/"
        one = self.version("1", {"companion-update.path": (unit + "companion-update.path", 0o644, True),
                                 "companion-core.service": (unit + "companion-core.service", 0o644, True)})
        two = self.version("2", {})
        with open(os.path.join(two, "system", "files.json"), "w") as f:
            json.dump({"format": 1, "files": [
                {"source": "x.conf", "path": "etc/x.conf", "mode": 0o644},                    # not a system file's place
                {"source": "../../evil", "path": unit + "evil.service", "mode": 0o644},        # not in its system folder
                {"source": "y.service", "path": unit + "../../../etc/shadow", "mode": 0o644},  # climbing out
                {"source": "z.service", "path": "/" + unit + "z.service", "mode": 0o644},      # from the top
                {"source": "w.service", "path": unit + "w.service", "mode": 0o4755}]}, f)      # not a system file's mode
        self.assertEqual(self.updater.system_files_of(two), ([], False),
                         "none of these is put in place, and such a list is not trusted to take anything away")
        self.updater.install_system_files(one)
        self.calls_made()
        self.updater.install_system_files(two, one)
        for name in ("companion-update.path", "companion-core.service"):
            self.assertTrue(os.path.isfile(self.at(unit + name)), "kept: %s" % name)
        self.assertEqual(self.calls_made(), [], "nothing stopped or switched off")

    def test_where_a_system_file_may_go(self):
        """Our own folders, and the system's folders for settings, where a file of ours has "companion" in its name
        or its folder's: never one of the operating system's own files."""
        good = ("usr/local/lib/companion/helper", "usr/local/lib/companion-tvbox/stage-in-weston",
                "etc/modprobe.d/companion-sound.conf", "etc/udev/hwdb.d/60-companion-remote.hwdb",
                "etc/NetworkManager/conf.d/companion-wifi.conf", "etc/systemd/journald.conf.d/companion.conf",
                "etc/systemd/system/companion-stage.service.d/tvbox.conf", "etc/sysctl.d/90-companion.conf")
        bad = ("etc/modprobe.d/alsa-base.conf", "etc/default/companion", "etc/systemd/system.conf", "etc/passwd",
               "etc/udev/rules.d/", "usr/local/lib/companion/", "etc/systemd/system/getty@tty1.service",
               "usr/local/bin/companion-tool")
        for path in good:
            self.assertTrue(self.updater._good_entry({"source": "x", "path": path, "mode": 0o644}), path)
        for path in bad:
            self.assertFalse(self.updater._good_entry({"source": "x", "path": path, "mode": 0o644}), path)

    def test_a_list_without_the_updaters_own_services_takes_nothing_away(self):
        unit = "etc/systemd/system/"
        one = self.version("1", {"companion-update.path": (unit + "companion-update.path", 0o644, True),
                                 "companion-usb.service": (unit + "companion-usb.service", 0o644, True)})
        two = self.version("2", {"companion-new.service": (unit + "companion-new.service", 0o644, True)})
        self.updater.install_system_files(one)
        self.calls_made()
        self.updater.install_system_files(two, one)
        self.assertTrue(os.path.isfile(self.at(unit + "companion-usb.service")),
                        "a list leaving out the updater's own services is not trusted to take anything away")
        self.assertTrue(os.path.isfile(self.at(unit + "companion-new.service")), "its files are still put in place")
        self.assertEqual(self.calls_made(), ["daemon-reload"], "and nothing is switched on or off")

    def test_a_version_from_before_versions_listed_their_files(self):
        unit = "etc/systemd/system/"
        old = self.version("1", {"companion-usb.service": ("ignored", 0o644, False),
                                 "99-companion-backlight.rules": ("ignored", 0o644, False)}, listed=False)
        found, own = self.updater.system_files_of(old)
        self.assertEqual(sorted((e["source"], e["path"]) for e in found), [
            ("99-companion-backlight.rules", "etc/udev/rules.d/99-companion-backlight.rules"),
            ("companion-usb.service", unit + "companion-usb.service")], "this updater's list, for the files it has")
        self.assertFalse(own, "put in place, but not trusted to take anything away")
        software_only = os.path.join(self.dir.name, "opt", "releases", "0")
        os.makedirs(software_only)
        self.assertEqual(self.updater.system_files_of(software_only), (None, False), "no system folder: not known")
        two = self.version("2", {"companion-new.service": (unit + "companion-new.service", 0o644, True)})
        self.updater.install_system_files(two, software_only)
        self.assertEqual(self.calls_made(), ["daemon-reload"], "from a version not known, nothing is switched on or off")

    def test_the_lists_agree_with_the_card_installers(self):
        for kind in ("pi", "tvbox"):
            for entry in self.updater.system_files_list(kind):
                self.assertTrue(self.updater._good_entry(entry), entry)
            units = {self.updater._unit_of(entry["path"]) for entry in self.updater.system_files_list(kind)}
            self.assertLessEqual(self.updater.KEPT_SERVICES, units, "every version lists the updater's own services")

        def units(text, verb):
            text = text.replace("\\\n", " ")
            return {word for found in re.findall(r"systemctl %s ([^\n|&;]*)" % verb, text) for word in found.split()
                    if word.startswith("companion-")}
        with open(os.path.join(REPO, "device", "install.sh"), encoding="utf-8") as f:
            pi = f.read()
        with open(os.path.join(REPO, "tvbox", "install.sh"), encoding="utf-8") as f:
            box = f.read()
        how = ("SWITCHED_ON (device/updater/companion-update.py) must name the services the card installers switch "
               "on: ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md, step 5")
        self.assertEqual(self.updater.SWITCHED_ON["pi"], units(pi, "enable"), how)
        self.assertEqual(self.updater.SWITCHED_ON["tvbox"],
                         (units(pi, "enable") - units(box, "disable")) | units(box, "enable"), how)
        self.assertIn('--system-files pi > "$STAGING/system/files.json"', pi)
        self.assertIn('--system-files tvbox > "$RELEASE/system/files.json"', box)
        out = subprocess.run([sys.executable, os.path.join(REPO, "device", "updater", "companion-update.py"),
                              "--system-files", "tvbox"], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), {"format": 1, "files": self.updater.system_files_list("tvbox")})


class ReadOnlySystemTest(unittest.IsolatedAsyncioTestCase):
    """Power-cut protection (docs/33-finishing.md): the device's side of a read-only system."""

    async def test_the_time_zone_is_kept_on_the_data_partition(self):
        import companion.device as device_module
        from companion.audio import Speaker
        from companion.device import Device
        sys.path.insert(0, os.path.dirname(__file__))
        from fakes import FakeStage
        with tempfile.TemporaryDirectory() as d:
            zoneinfo = os.path.join(d, "zoneinfo")
            for zone in ("Etc/UTC", "Australia/Perth"):
                os.makedirs(os.path.dirname(os.path.join(zoneinfo, zone)), exist_ok=True)
                open(os.path.join(zoneinfo, zone), "w").close()
            time_dir = os.path.join(d, "data", "system", "time")
            os.makedirs(time_dir)
            os.symlink(os.path.join(zoneinfo, "Etc/UTC"), os.path.join(time_dir, "localtime"))
            localtime = os.path.join(d, "etc-localtime")
            os.symlink(os.path.join(time_dir, "localtime"), localtime)
            old = (device_module.TIME_DIR, device_module.LOCALTIME, device_module.ZONEINFO)
            device_module.TIME_DIR, device_module.LOCALTIME, device_module.ZONEINFO = time_dir, localtime, zoneinfo
            ran = []

            async def run(*args, **kwargs):
                ran.append(args)
            try:
                device = Device(os.path.join(d, "dev"), speaker=Speaker(command=None, realtime=False), stage=FakeStage(),
                                run=run)
                self.assertEqual(device.timezone(), "Etc/UTC")
                real_zoneinfo = "/usr/share/zoneinfo/Australia/Perth"
                if os.path.isfile(real_zoneinfo):       # the zone is checked against the real zone files
                    await device.set_timezone("Australia/Perth")
                    self.assertEqual(ran, [], "not through timedatectl, which would write to the read-only system")
                    self.assertEqual(device.timezone(), "Australia/Perth")
                    self.assertEqual(os.readlink(localtime), os.path.join(time_dir, "localtime"), "/etc/localtime is untouched")
            finally:
                device_module.TIME_DIR, device_module.LOCALTIME, device_module.ZONEINFO = old

    def test_models_an_update_brings_are_preferred_to_those_the_device_came_with(self):
        import companion.device as device_module
        from companion.audio import Speaker
        from companion.device import Device
        sys.path.insert(0, os.path.dirname(__file__))
        from fakes import FakeStage
        with tempfile.TemporaryDirectory() as d:
            factory = os.path.join(d, "factory")
            os.makedirs(os.path.join(factory, "stt"))
            old = device_module.FACTORY_MODELS
            device_module.FACTORY_MODELS = factory
            try:
                device = Device(os.path.join(d, "dev"), speaker=Speaker(command=None, realtime=False), stage=FakeStage())
                self.assertEqual(device.model_dir("stt"), os.path.join(factory, "stt"))
                self.assertEqual(device.model_dir("tts"), os.path.join(d, "dev", "models", "tts"), "neither: the data folder")
                os.makedirs(os.path.join(d, "dev", "models", "stt"))
                self.assertEqual(device.model_dir("stt"), os.path.join(d, "dev", "models", "stt"))
            finally:
                device_module.FACTORY_MODELS = old

    def test_an_update_makes_the_system_writable_only_while_it_works(self):
        with tempfile.TemporaryDirectory() as d:
            spec = importlib.util.spec_from_file_location(
                "updater_ro", os.path.join(REPO, "device", "updater", "companion-update.py"))
            updater = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(updater)
            mounts = os.path.join(d, "mounts")
            with open(mounts, "w") as f:
                f.write("/dev/mmcblk0p2 / ext4 ro,noatime 0 0\n/dev/mmcblk0p3 /data ext4 rw,noatime 0 0\n")
            self.assertTrue(updater._read_only("/", mounts))
            self.assertFalse(updater._read_only("/data", mounts))
            calls = os.path.join(d, "calls")
            fake_mount = os.path.join(d, "mount")
            with open(fake_mount, "w") as f:
                f.write("#!/bin/sh\necho \"$*\" >> %s\n" % calls)
            os.chmod(fake_mount, 0o755)
            updater.MOUNT, updater.ETC = fake_mount, "/"
            updater._read_only = lambda path="/", mounts="/proc/mounts": True
            with updater.system_writable():
                with open(calls) as f:
                    self.assertEqual(f.read().split("\n")[0], "-o remount,rw /")
            with open(calls) as f:
                self.assertEqual(f.read().strip().split("\n"), ["-o remount,rw /", "-o remount,ro /"])
            os.remove(calls)
            updater._read_only = lambda path="/", mounts="/proc/mounts": False
            with updater.system_writable():
                pass
            self.assertFalse(os.path.exists(calls), "a writable system is left alone")

    async def test_the_settings_page_says_when_the_storage_had_to_be_made_again(self):
        from aiohttp.test_utils import TestClient, TestServer
        from companion.audio import Speaker
        from companion.device import Device
        from companion.web import make_app
        sys.path.insert(0, os.path.dirname(__file__))
        from fakes import FakeStage
        with tempfile.TemporaryDirectory() as d:
            device = Device(d, speaker=Speaker(command=None, realtime=False), stage=FakeStage())
            self.assertFalse(device.status()["storage_recovered"])
            open(os.path.join(d, "storage-recovered"), "w").close()
            self.assertTrue(device.status()["storage_recovered"])
            client = TestClient(TestServer(make_app(device)))
            await client.start_server()
            try:
                h = {"X-Companion": "1"}
                await client.post("/api/setup", json={"password": "a good password"}, headers=h)
                r = await client.post("/api/storage-recovered/seen", json={}, headers=h)
                self.assertEqual(r.status, 200)
                self.assertFalse(device.status()["storage_recovered"])
            finally:
                await client.close()



class ImageBuilderTest(unittest.TestCase):
    def test_the_image_builder_copies_in_everything_the_installer_reads(self):
        with open(os.path.join(REPO, "device", "install.sh"), encoding="utf-8") as f:
            install = f.read()
        with open(os.path.join(REPO, "device", "build-image.sh"), encoding="utf-8") as f:
            copied = re.search(r"-cf - ([^)]*)\)", f.read()).group(1).split()
        for path in sorted(set(re.findall(r"\$REPO/([A-Za-z0-9_./-]+)", install))):
            if path == "stage" or path.startswith("stage/target/"):
                continue                      # the stage program is handed over on its own
            self.assertTrue(any(path == c or path.startswith(c + "/") for c in copied),
                            "install.sh reads %s, which build-image.sh does not copy into the image" % path)


class SourceCodeTest(unittest.TestCase):
    """device/fetch-sources.py: the image's package sources, as source-code sources with the image's keys."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("fetch_sources_check", os.path.join(REPO, "device", "fetch-sources.py"))
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)

    def test_the_images_sources_become_source_code_sources_with_its_own_keys(self):
        deb822 = ("Types: deb\nURIs: http://archive.raspberrypi.com/debian/\nSuites: trixie\nComponents: main\n"
                  "Signed-By: /usr/share/keyrings/raspberrypi-archive-keyring.pgp\n")
        out = self.tool.source_entries(deb822, "raspi.sources", "/work/keys",
                                       {"raspberrypi-archive-keyring.pgp": "raspberrypi-archive-keyring.gpg"})
        self.assertIn("Types: deb-src\n", out)
        self.assertIn("Signed-By: /work/keys/raspberrypi-archive-keyring.gpg", out)
        one_line = "deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] http://deb.debian.org/debian trixie main\n# deb x\n"
        out = self.tool.source_entries(one_line, "debian.list", "/work/keys", {})
        self.assertEqual(out, "deb-src [signed-by=/work/keys/debian-archive-keyring.gpg] http://deb.debian.org/debian trixie main\n")
        self.assertEqual(self.tool.source_entries("anything", "notes.txt", "/k", {}), "")
        two = ("Types: deb\nURIs: http://deb.debian.org/debian/\nSuites: trixie trixie-updates\nComponents: main\n"
               "Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp\n\nTypes: deb\n"
               "URIs: http://deb.debian.org/debian-security/\nSuites: trixie-security\nComponents: main\n"
               "Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp\n")
        out = self.tool.source_entries(two, "debian.sources", "/k", {"debian-archive-keyring.pgp": "d.gpg"})
        self.assertEqual(len(out.split("\n\n")), 2, "the two entries stay apart")
        self.assertEqual(out.count("Signed-By: /k/d.gpg\n"), 2)

    def test_the_archives_and_their_pool_folders_are_read_from_the_image(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "sources"))
            with open(os.path.join(d, "sources", "debian.sources"), "w") as f:
                f.write("Types: deb\nURIs: http://deb.debian.org/debian/\nSuites: trixie trixie-updates\n"
                        "Components: main non-free-firmware\n\nTypes: deb\nURIs: http://x.example/off\nSuites: a\n"
                        "Components: main\nEnabled: no\n")
            with open(os.path.join(d, "sources", "raspi.list"), "w") as f:
                f.write("deb [arch=arm64] http://archive.raspberrypi.com/debian/ trixie main\n")
            self.assertEqual(self.tool.archives(d), [("http://deb.debian.org/debian", "main"),
                                                     ("http://deb.debian.org/debian", "non-free-firmware"),
                                                     ("http://archive.raspberrypi.com/debian", "main")])
        self.assertEqual(self.tool.pool_folder("libcamera"), "libc")
        self.assertEqual(self.tool.pool_folder("raspi-config"), "r")
        dsc = ("Format: 3.0 (native)\nChecksums-Sha256:\n abc123 38628 raspi-config_1.tar.xz\nFiles:\n"
               " d41d 38628 raspi-config_1.tar.xz\n")
        self.assertEqual(self.tool.dsc_files(dsc), [("raspi-config_1.tar.xz", "abc123")])

    def test_each_source_package_is_fetched_once_at_the_images_version(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "packages.tsv")
            with open(path, "w") as f:
                f.write("libc6\t2.41-12\tglibc\t2.41-12\tarm64\nlibc-bin\t2.41-12\tglibc\t2.41-12\tarm64\n"
                        "zlib1g\t1:1.3.dfsg-4+b1\tzlib\t1:1.3.dfsg-4\tarm64\n")
            self.assertEqual(self.tool.read_packages(path), [("glibc", "2.41-12"), ("zlib", "1:1.3.dfsg-4")])

if __name__ == "__main__":
    unittest.main()
