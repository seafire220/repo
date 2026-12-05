"""Software updates: signed, checked twice, installed beside the running version, and undone when the new
version does not start (docs/32-updates.md)."""
import asyncio
import http.server
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from companion import updates  # noqa: E402
from companion.updates import UpdateError, Updates, newer, read_update, version_key  # noqa: E402

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
INSTALLER = os.path.join(REPO, "device", "updater", "companion-update.py")


def load_installer():
    spec = importlib.util.spec_from_file_location("installer", INSTALLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_release_tool():
    spec = importlib.util.spec_from_file_location("release_tool", os.path.join(REPO, "device", "release.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_key(folder, name="key"):
    private = os.path.join(folder, name + "-private.pem")
    public = os.path.join(folder, name + ".pem")
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", private], check=True, capture_output=True)
    with open(public, "wb") as f:
        f.write(subprocess.run(["openssl", "pkey", "-in", private, "-pubout"], check=True, capture_output=True).stdout)
    return private, public


class Workshop:
    """The owner's side: a key pair and updates made with device/release.py."""

    def __init__(self, folder):
        self.folder = folder
        self.private, self.public = make_key(folder)
        self.tool = load_release_tool()
        self.tool.STEPS = os.path.join(folder, "steps")        # one-off steps: none unless a test makes some
        self.stage = os.path.join(folder, "stage-binary")
        with open(self.stage, "wb") as f:
            f.write(b"\x7fELF fake stage for tests")

    def make(self, version, notes="Fixes things.", out=None, models=None, kind="pi"):
        out = out or os.path.join(self.folder, "dist-%s-%s" % (kind, version))
        return self.tool.build(version, self.stage, self.private, out, notes=notes, any_arch=True, public_key=self.public,
                               models=models, kind=kind)


TV_ADDRESS = "https://github.com/seafire220/update-repo-tv/releases/latest/download/latest.json"


def rewritten(unsigned, out, change):
    """An unsigned update with its payload changed by change(name, data) (None takes the file out), its description's
    hash made to match, so that only what was changed is wrong."""
    with tarfile.open(unsigned) as t:
        manifest = json.loads(t.extractfile("manifest.json").read())
        inner = io.BytesIO(t.extractfile("payload.tar.gz").read())
    rebuilt = io.BytesIO()
    with tarfile.open(fileobj=inner, mode="r:gz") as old, tarfile.open(fileobj=rebuilt, mode="w:gz") as new:
        for member in old.getmembers():
            data = old.extractfile(member).read() if member.isfile() else None
            if member.isfile():
                data = change(member.name, data)
                if data is None:
                    continue
                member.size = len(data)
            new.addfile(member, io.BytesIO(data) if data is not None else None)
    payload = rebuilt.getvalue()
    manifest["payload_sha256"] = __import__("hashlib").sha256(payload).hexdigest()
    with tarfile.open(out, "w:") as t:
        for name, data in (("manifest.json", json.dumps(manifest).encode()), ("payload.tar.gz", payload)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return out


def payload_of(bundle):
    """An update's payload: {name: bytes}."""
    with tarfile.open(bundle) as t:
        data = t.extractfile("payload.tar.gz").read()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as payload:
        return {m.name: payload.extractfile(m).read() for m in payload.getmembers() if m.isfile()}


def fake_app(folder, version, public_key, url="", product=None):
    """Software installed the way an image built before updates had it: core, bin and share as folders."""
    app = os.path.join(folder, "opt")
    os.makedirs(os.path.join(app, "core", "companion"))
    with open(os.path.join(app, "core", "companion", "__main__.py"), "w") as f:
        f.write("# the old core\n")
    with open(os.path.join(app, "core", "companion", "VERSION"), "w") as f:
        f.write(version + "\n")
    os.makedirs(os.path.join(app, "bin"))
    with open(os.path.join(app, "bin", "stage"), "w") as f:
        f.write("old stage")
    os.makedirs(os.path.join(app, "share"))
    with open(public_key, "rb") as src, open(os.path.join(app, "share", "update-key.pem"), "wb") as dst:
        dst.write(src.read())
    with open(os.path.join(app, "share", "update.json"), "w") as f:
        json.dump(dict({"url": url}, **({"product": product} if product else {})), f)
    return app


class VersionTest(unittest.TestCase):
    def test_versions_compare_as_numbers(self):
        self.assertTrue(newer("2026.11.21", "2026.11.20"))
        self.assertTrue(newer("2026.12.1", "2026.11.30"))
        self.assertTrue(newer("2026.11.21.2", "2026.11.21"))
        self.assertFalse(newer("2026.11.21", "2026.11.21.0"))
        self.assertTrue(newer("2026.11.21", "0"), "a development copy takes any release")
        self.assertTrue(newer("2026.11.21", "0.20261120101010"))
        self.assertEqual(version_key("2026.11.21-rc1"), (2026, 11, 21))


class SignatureTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.shop = Workshop(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def test_only_a_signed_newer_update_for_this_device_is_accepted(self):
        bundle = self.shop.make("2026.12.1")
        manifest = read_update(bundle, self.shop.public, installed="2026.11.20")
        self.assertEqual((manifest["version"], manifest["notes"], manifest["product"]), ("2026.12.1", "Fixes things.", "companion"))
        _, stranger = make_key(self.dir.name, "stranger")
        with self.assertRaisesRegex(UpdateError, "not signed by this device's maker"):
            read_update(bundle, stranger, installed="2026.11.20")
        with self.assertRaisesRegex(UpdateError, "not newer"):
            read_update(bundle, self.shop.public, installed="2026.12.1")
        with self.assertRaisesRegex(UpdateError, "not newer"):
            read_update(bundle, self.shop.public, installed="2027.1.1")

    def test_a_tampered_or_strange_file_is_refused(self):
        bundle = self.shop.make("2026.12.1")
        with tarfile.open(bundle) as t:
            parts = {m.name: t.extractfile(m).read() for m in t.getmembers()}
        evil = os.path.join(self.dir.name, "evil.update")
        with tarfile.open(evil, "w:") as t:
            for name, data in parts.items():
                if name == "payload.tar.gz":
                    data = data[:-10] + b"0123456789"
                info = tarfile.TarInfo(name)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        with self.assertRaisesRegex(UpdateError, "do not match its signed description"):
            read_update(evil, self.shop.public, installed="0")
        extra = os.path.join(self.dir.name, "extra.update")
        with tarfile.open(extra, "w:") as t:
            for name, data in list(parts.items()) + [("run-me.sh", b"rm -rf /")]:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        with self.assertRaisesRegex(UpdateError, "should not"):
            read_update(extra, self.shop.public, installed="0")
        junk = os.path.join(self.dir.name, "junk.update")
        with open(junk, "wb") as f:
            f.write(b"not a tar file at all" * 100)
        with self.assertRaisesRegex(UpdateError, "not an update file"):
            read_update(junk, self.shop.public, installed="0")

    def test_the_release_tool_will_not_sign_with_a_key_devices_do_not_have(self):
        stranger_private, _ = make_key(self.dir.name, "stranger")
        with self.assertRaisesRegex(self.shop.tool.ReleaseError, "does not match"):
            self.shop.tool.build("2026.12.1", self.shop.stage, stranger_private, self.dir.name, any_arch=True,
                                 public_key=self.shop.public)
        with self.assertRaisesRegex(self.shop.tool.ReleaseError, "64-bit ARM"):
            self.shop.tool.build("2026.12.1", self.shop.stage, self.shop.private, self.dir.name,
                                 public_key=self.shop.public)

    def test_signatures_made_in_python_are_what_openssl_makes(self):
        # The release tool signs without OpenSSL (a Mac's openssl may lack Ed25519); devices check with
        # OpenSSL. Ed25519 is deterministic, so the two must give the very same bytes.
        tool = self.shop.tool
        message = os.urandom(2000)
        path = os.path.join(self.dir.name, "message")
        with open(path, "wb") as f:
            f.write(message)
        by_openssl = subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", self.shop.private, "-rawin", "-in", path],
                                    check=True, capture_output=True).stdout
        self.assertEqual(tool.ed25519.sign(tool.read_key(self.shop.private), message), by_openssl)
        with open(self.shop.public, "rb") as f:
            self.assertEqual(tool.ed25519.public_pem(tool.ed25519.public_key(tool.read_key(self.shop.private))), f.read())

    def test_keys_made_without_openssl_work_with_devices(self):
        tool = self.shop.tool
        public = os.path.join(self.dir.name, "project", "update-key.pem")
        private = tool.keygen(os.path.join(self.dir.name, "signing"), public_key=public)
        self.assertEqual(os.stat(private).st_mode & 0o777, 0o600, "only its owner can read the private key")
        with self.assertRaisesRegex(tool.ReleaseError, "already exists"):
            tool.keygen(os.path.join(self.dir.name, "signing"), public_key=public)
        bundle = tool.build("2026.12.1", self.shop.stage, private, os.path.join(self.dir.name, "d"), any_arch=True,
                            public_key=public)
        self.assertEqual(read_update(bundle, public, installed="0")["version"], "2026.12.1")
        self.assertTrue(tool.check(private, public_key=public))
        self.assertFalse(tool.check(self.shop.private, public_key=public))
        with open(os.path.join(self.dir.name, "not-a-key.pem"), "w") as f:
            f.write("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----\n")
        with self.assertRaisesRegex(tool.ReleaseError, "SSH key"):
            tool.read_key(os.path.join(self.dir.name, "not-a-key.pem"))
        with self.assertRaisesRegex(tool.ReleaseError, "no private key"):
            tool.read_key(os.path.join(self.dir.name, "missing.pem"))

    def test_an_update_built_on_github_is_signed_on_the_owners_computer_after_checks(self):
        tool = self.shop.tool
        out = os.path.join(self.dir.name, "built")
        unsigned = tool.build("2026.12.1", self.shop.stage, None, out, notes="Kinder.", any_arch=True,
                              public_key=self.shop.public, unsigned=True)
        self.assertTrue(unsigned.endswith("companion-2026.12.1.unsigned.update"))
        with self.assertRaisesRegex(UpdateError, "incomplete|not signed"):
            read_update(unsigned, self.shop.public, installed="0")
        stranger_private, _ = make_key(self.dir.name, "stranger")
        with self.assertRaisesRegex(tool.ReleaseError, "different public key"):
            tool.sign(unsigned, stranger_private, public_key=self.shop.public)
        signed = tool.sign(unsigned, self.shop.private, public_key=self.shop.public)
        self.assertEqual(os.path.basename(signed), "companion-2026.12.1.update")
        self.assertEqual(read_update(signed, self.shop.public, installed="2026.11.20")["notes"], "Kinder.")
        with open(os.path.join(out, "latest.json")) as f:
            latest = json.load(f)
        self.assertEqual((latest["version"], latest["url"], latest["size"]),
                         ("2026.12.1", "companion-2026.12.1.update", os.path.getsize(signed)))
        # A file changed after it was built is not signed.
        with tarfile.open(unsigned) as t:
            parts = {m.name: t.extractfile(m).read() for m in t.getmembers()}
        changed = os.path.join(self.dir.name, "changed.unsigned.update")
        with tarfile.open(changed, "w:") as t:
            for name, data in parts.items():
                data = data[:-4] + b"evil" if name == "payload.tar.gz" else data
                info = tarfile.TarInfo(name)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        with self.assertRaisesRegex(tool.ReleaseError, "do not match"):
            tool.sign(changed, self.shop.private, public_key=self.shop.public)

    def test_the_project_carries_the_owners_key_and_update_address(self):
        tool = self.shop.tool
        key = tool.read_public()
        self.assertEqual(len(key), 32)
        self.assertTrue(tool.update_address().startswith("https://"), "devices know where to look for updates")
        self.assertIn("/seafire220/update-repo/", tool.update_address())
        self.assertEqual(tool.update_address(tool.KINDS["tvbox"]["address"]), TV_ADDRESS,
                         "TV boxes look in their own repository")

    def test_each_kind_of_device_takes_only_its_own_updates(self):
        box_update = self.shop.make("2026.12.1", notes="For boxes.", kind="tvbox")
        self.assertEqual(os.path.basename(box_update), "companion-tvbox-2026.12.1.update")
        with open(os.path.join(os.path.dirname(box_update), "latest.json")) as f:
            self.assertEqual(json.load(f)["url"], "companion-tvbox-2026.12.1.update")
        manifest = read_update(box_update, self.shop.public, installed="2026.11.20", product="companion-tvbox")
        self.assertEqual((manifest["product"], manifest["notes"]), ("companion-tvbox", "For boxes."))
        with self.assertRaisesRegex(UpdateError, "for a TV box, not this device"):
            read_update(box_update, self.shop.public, installed="2026.11.20")          # on a Pi
        pi_update = self.shop.make("2026.12.1")
        with self.assertRaisesRegex(UpdateError, "for the Raspberry Pi device, not this device"):
            read_update(pi_update, self.shop.public, installed="2026.11.20", product="companion-tvbox")
        box, pi = payload_of(box_update), payload_of(pi_update)
        self.assertEqual(json.loads(box["share/update.json"]), {"url": TV_ADDRESS, "product": "companion-tvbox"},
                         "after a box update, the box still looks in its own repository, for its own updates")
        self.assertIn("/seafire220/update-repo/", json.loads(pi["share/update.json"])["url"])
        self.assertNotIn("product", json.loads(pi["share/update.json"]), "the Pi's as before")
        for name in ("tvbox.conf", "companion-tvbox-screen", "companion-tvbox-install", "stage-in-weston",
                     "companion-tvbox-sound.service", "check-on-box.sh"):
            self.assertIn("system/tvbox/" + name, box, "the box's own files go with its updates")
        self.assertFalse([n for n in pi if n.startswith("system/tvbox/")], "and only with its updates")
        installer = load_installer()
        for payload, kind in ((pi, "pi"), (box, "tvbox")):
            listed = json.loads(payload["system/files.json"])
            self.assertEqual(listed, {"format": 1, "files": installer.system_files_list(kind)},
                             "each version lists its own system files, as the device's updater has them")
            for entry in listed["files"]:
                self.assertIn("system/" + entry["source"], payload, "and carries each one it lists")
        self.assertEqual(set(self.shop.tool.TVBOX_FILES), set(load_installer().TVBOX_FILES),
                         "the installer knows where each of the box's files goes (ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md)")

    def test_no_update_is_built_while_the_system_files_are_not_set_up(self):
        """The build checks the lists the instructions describe agree, and says where to read how."""
        tool = self.shop.tool
        out = os.path.join(self.dir.name, "not-built")

        def build(kind="pi"):
            return tool.build("2026.12.1", self.shop.stage, None, out, any_arch=True, public_key=self.shop.public,
                              unsigned=True, kind=kind)
        saved = dict(tool.TVBOX_FILES), dict(tool.SYSTEM_FILES)
        try:
            tool.TVBOX_FILES["companion-tvbox-new"] = "tvbox/bin/companion-tvbox-new"
            with self.assertRaisesRegex(tool.ReleaseError, r"ADDING-FILES-FOR-THE-PI-OR-TV-BOX\.md.*"
                                        r"companion-tvbox-new is in device/release\.py's TVBOX_FILES only"):
                build("tvbox")
            tool.TVBOX_FILES.clear()
            tool.TVBOX_FILES.update(saved[0])
            tool.SYSTEM_FILES["companion-core.service"] = "device/systemd/moved-away.service"
            with self.assertRaisesRegex(tool.ReleaseError, "not in the project: device/systemd/moved-away.service"):
                build()
        finally:
            tool.TVBOX_FILES.clear()
            tool.TVBOX_FILES.update(saved[0])
            tool.SYSTEM_FILES.clear()
            tool.SYSTEM_FILES.update(saved[1])
        self.assertFalse(os.path.exists(out), "nothing was built")
        self.assertTrue(os.path.isfile(build()))

    def test_an_update_whose_list_of_system_files_devices_would_not_trust_is_not_signed(self):
        tool = self.shop.tool
        unsigned = tool.build("2026.12.1", self.shop.stage, None, os.path.join(self.dir.name, "listed"), any_arch=True,
                              public_key=self.shop.public, unsigned=True)

        def listing(change):
            def edit(name, data):
                if name != "system/files.json":
                    return data
                listed = json.loads(data)
                change(listed["files"])
                return json.dumps(listed).encode()
            return edit
        wrong = {
            "going where devices put none": listing(lambda files: files.append(
                {"source": "companion-core.service", "path": "etc/x.conf", "mode": 0o644})),
            "listed but not carried": lambda name, data: None if name == "system/companion-usb.service" else data,
            "the updater's own services left out": listing(lambda files: files.remove(
                next(e for e in files if e["path"].endswith("/companion-update.path")))),
        }
        for n, (why, change) in enumerate(wrong.items()):
            update = rewritten(unsigned, os.path.join(self.dir.name, "wrong-%d.unsigned.update" % n), change)
            with self.assertRaisesRegex(tool.ReleaseError, why + r".*ADDING-FILES-FOR-THE-PI-OR-TV-BOX\.md"):
                tool.sign(update, self.shop.private, public_key=self.shop.public)
        # One made before versions listed their system files is still signed, with a note.
        old = rewritten(unsigned, os.path.join(self.dir.name, "old.unsigned.update"),
                        lambda name, data: None if name == "system/files.json" else data)
        said = io.StringIO()
        with __import__("contextlib").redirect_stdout(said):
            tool.sign(old, self.shop.private, public_key=self.shop.public)
        self.assertIn("does not list its system files", said.getvalue())

    def test_the_owner_signs_box_updates_the_same_way(self):
        tool = self.shop.tool
        out = os.path.join(self.dir.name, "tv-built")
        unsigned = tool.build("2026.12.1", self.shop.stage, None, out, any_arch=True, public_key=self.shop.public,
                              unsigned=True, kind="tvbox")
        self.assertTrue(unsigned.endswith("companion-tvbox-2026.12.1.unsigned.update"))
        signed = tool.sign(unsigned, self.shop.private, public_key=self.shop.public)
        self.assertEqual(os.path.basename(signed), "companion-tvbox-2026.12.1.update")
        read_update(signed, self.shop.public, installed="2026.11.20", product="companion-tvbox")
        # An update that says it is for boxes but would move them to the Pi's updates is not signed.
        with tarfile.open(unsigned) as t:
            manifest = json.loads(t.extractfile("manifest.json").read())
            inner = io.BytesIO(t.extractfile("payload.tar.gz").read())
        rebuilt = io.BytesIO()
        with tarfile.open(fileobj=inner, mode="r:gz") as old, tarfile.open(fileobj=rebuilt, mode="w:gz") as new:
            for member in old.getmembers():
                data = old.extractfile(member).read() if member.isfile() else None
                if member.name == "share/update.json":
                    data = json.dumps({"url": "https://example.com/latest.json"}).encode()
                    member.size = len(data)
                new.addfile(member, io.BytesIO(data) if data is not None else None)
        payload = rebuilt.getvalue()
        manifest["payload_sha256"] = __import__("hashlib").sha256(payload).hexdigest()
        wrong = os.path.join(self.dir.name, "wrong.unsigned.update")
        with tarfile.open(wrong, "w:") as t:
            for name, data in (("manifest.json", json.dumps(manifest).encode()), ("payload.tar.gz", payload)):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        with self.assertRaisesRegex(tool.ReleaseError, "for TV boxes, but devices that installed it"):
            tool.sign(wrong, self.shop.private, public_key=self.shop.public)


class FetchTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.shop = Workshop(self.dir.name)
        self.bundle = self.shop.make("2026.12.1", notes="Better memory.")
        self.dist = os.path.dirname(self.bundle)
        self.served = []

        async def serve(request):
            name = request.match_info["name"]
            self.served.append(name)
            path = os.path.join(self.dist, name)
            if not os.path.isfile(path):
                raise web.HTTPNotFound()
            with open(path, "rb") as f:
                data = f.read()
            if name.endswith(".update") and getattr(self, "damage", False):
                data = data[:-1] + b"!"
            return web.Response(body=data)
        app = web.Application()
        app.router.add_get("/updates/{name}", serve)
        self.server = TestServer(app)
        await self.server.start_server()
        self.url = str(self.server.make_url("/updates/latest.json"))
        self.app = fake_app(self.dir.name, "2026.11.20", self.shop.public, self.url)
        self.data = os.path.join(self.dir.name, "data")
        self.old_version = updates.current_version
        updates.current_version = lambda: "2026.11.20"

    async def asyncTearDown(self):
        updates.current_version = self.old_version
        await self.server.close()
        self.dir.cleanup()

    async def test_the_device_finds_fetches_checks_and_asks_for_an_update(self):
        device_side = Updates(self.data, app=self.app)
        self.assertEqual(device_side.status()["online"], True)
        found = await device_side.check()
        self.assertEqual((found["version"], found["notes"]), ("2026.12.1", "Better memory."))
        self.assertTrue(found["url"].endswith("/updates/companion-2026.12.1.update"), "relative to latest.json")
        await device_side.download(found)
        status = device_side.status()
        self.assertEqual({k: status["ready"][k] for k in ("version", "notes", "kind")},
                         {"version": "2026.12.1", "notes": "Better memory.", "kind": "software"})
        self.assertGreater(status["ready"]["size"], 0)
        self.assertEqual(device_side.request_install(), "2026.12.1")
        with open(os.path.join(self.data, "updates", "request.json")) as f:
            request = json.load(f)
        self.assertEqual((request["do"], os.path.basename(request["bundle"])), ("install", "companion-2026.12.1.update"))
        with self.assertRaisesRegex(UpdateError, "no earlier version"):
            device_side.request_rollback()

    async def test_a_damaged_download_is_refused_and_nothing_is_kept(self):
        self.damage = True
        device_side = Updates(self.data, app=self.app)
        found = await device_side.check()
        with self.assertRaisesRegex(UpdateError, "damaged"):
            await device_side.download(found)
        self.assertIsNone(device_side.status()["ready"])
        self.assertEqual([n for n in os.listdir(os.path.join(self.data, "updates")) if n.endswith((".update", ".part"))], [])

    async def test_nothing_newer_means_up_to_date(self):
        updates.current_version = lambda: "2026.12.1"
        device_side = Updates(self.data, app=self.app)
        self.assertIsNone(await device_side.check())
        self.assertIsNotNone(device_side.status()["checked"])

    async def test_an_update_address_with_nothing_published_yet_is_up_to_date(self):
        # A GitHub repository's releases/latest/download/latest.json answers 404 until the first release.
        os.remove(os.path.join(self.dist, "latest.json"))
        device_side = Updates(self.data, app=self.app)
        self.assertIsNone(await device_side.check())
        status = device_side.status()
        self.assertIsNotNone(status["checked"])
        self.assertIsNone(status["error"])


class SettingsPageTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from companion.audio import Speaker
        from companion.device import Device
        from companion.web import make_app
        from fakes import FakeStage
        self.dir = tempfile.TemporaryDirectory()
        self.shop = Workshop(self.dir.name)
        self.app = fake_app(self.dir.name, "2026.11.20", self.shop.public)
        self.device = Device(os.path.join(self.dir.name, "data"), speaker=Speaker(command=None, realtime=False),
                             stage=FakeStage())
        self.device.updates = Updates(self.device.data_dir, app=self.app)
        self.old_version = updates.current_version
        updates.current_version = lambda: "2026.11.20"
        self.client = TestClient(TestServer(make_app(self.device)))
        await self.client.start_server()

    async def asyncTearDown(self):
        updates.current_version = self.old_version
        await self.client.close()
        self.dir.cleanup()

    async def test_an_update_file_is_checked_shown_and_installed_from_the_settings_page(self):
        h = {"X-Companion": "1"}
        r = await self.client.get("/api/health")
        self.assertEqual(await r.json(), {"ok": True, "version": "2026.11.20"}, "open to the installer, without a login")
        r = await self.client.get("/api/update")
        self.assertEqual(r.status, 401, "everything else needs the password")
        await self.client.post("/api/setup", json={"password": "a good password"}, headers=h)
        status = await (await self.client.get("/api/update")).json()
        self.assertEqual((status["can_update"], status["online"], status["ready"]), (True, False, None))
        with open(os.path.join(self.dir.name, "junk.update"), "wb") as f:
            f.write(b"junk")
        r = await self.client.put("/api/update/file", data=b"junk", headers=h)
        self.assertEqual(r.status, 400)
        with open(self.shop.make("2026.12.1", notes="Kinder."), "rb") as f:
            r = await self.client.put("/api/update/file", data=f.read(), headers=h)
        self.assertEqual(await r.json(), {"ok": True, "version": "2026.12.1", "notes": "Kinder.", "kind": "software"})
        status = await (await self.client.get("/api/update")).json()
        self.assertEqual({k: status["ready"][k] for k in ("version", "notes")}, {"version": "2026.12.1", "notes": "Kinder."})
        r = await self.client.post("/api/update/install", headers=h)
        self.assertEqual(r.status, 200)
        request = os.path.join(self.device.data_dir, "updates", "request.json")
        for _ in range(100):
            if os.path.exists(request):
                break
            await asyncio.sleep(0.02)
        with open(request) as f:
            self.assertEqual(json.load(f)["do"], "install")
        r = await self.client.post("/api/update/rollback", headers=h)
        self.assertEqual(r.status, 400, "nothing earlier to go back to yet")
        r = await self.client.put("/api/update/settings", json={"auto_install": False}, headers=h)
        self.assertEqual((await r.json())["settings"], {"check": True, "auto_install": False})
        r = await self.client.put("/api/update/settings", json={"check": "yes"}, headers=h)
        self.assertEqual(r.status, 400)

    async def test_updates_install_themselves_only_at_night_when_nobody_is_talking(self):
        import datetime
        with open(self.shop.make("2026.12.1"), "rb") as f:
            data = f.read()
        part = os.path.join(self.device.updates.folder, "upload.part")
        with open(part, "wb") as f:
            f.write(data)
        self.device.updates.accept(part)
        with open(os.path.join(self.app, "share", "update.json"), "w") as f:
            json.dump({"url": "http://127.0.0.1:9/latest.json"}, f)
        day = datetime.datetime(2026, 11, 21, 14, 0).timestamp()
        night = datetime.datetime(2026, 11, 22, 3, 0).timestamp()

        async def step(now):
            self.device.updates._save(checked=int(now) - 60)        # checked a minute ago: no need to ask again
            return await self.device.update_step(now=now)
        self.assertEqual(await step(day), "waiting")
        self.device.last_talk = night - 600
        self.assertEqual(await step(night), "waiting", "someone talked ten minutes ago")
        self.device.last_talk = night - 3600
        self.assertEqual(await step(night), "installing")
        self.assertTrue(os.path.exists(os.path.join(self.device.updates.folder, "request.json")))
        self.device.store.update_settings({"updates": {"auto_install": False, "check": True}})
        os.remove(os.path.join(self.device.updates.folder, "request.json"))
        self.assertNotEqual(await step(night + 60), "installing")


class Health(http.server.BaseHTTPRequestHandler):
    version = ""

    def do_GET(self):
        body = json.dumps({"ok": True, "version": Health.version}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class InstallerTest(unittest.TestCase):
    """device/updater/companion-update.py, run as it is on the device, against a stand-in system."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = self.dir.name
        self.shop = Workshop(root)
        self.app = fake_app(root, "2026.11.20", self.shop.public)
        self.data = os.path.join(root, "data")
        self.etc = os.path.join(root, "etc-root")
        os.makedirs(os.path.join(self.data, "updates"))
        self.calls = os.path.join(root, "systemctl.log")
        self.systemctl = os.path.join(root, "systemctl")
        with open(self.systemctl, "w") as f:
            f.write("#!/bin/sh\necho \"$@\" >> %s\ncase \"$1\" in is-active) echo active;; show) echo 0;; esac\n" % self.calls)
        os.chmod(self.systemctl, 0o755)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Health)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def run_installer(self, request):
        with open(os.path.join(self.data, "updates", "request.json"), "w") as f:
            json.dump(request, f)
        env = dict(os.environ, COMPANION_APP=self.app, COMPANION_DATA=self.data, COMPANION_ETC=self.etc,
                   COMPANION_SYSTEMCTL=self.systemctl, COMPANION_HEALTH_WAIT="3", COMPANION_STAGE_WATCH="0",
                   COMPANION_HEALTH="http://127.0.0.1:%d/api/health" % self.server.server_address[1])
        done = subprocess.run([sys.executable, INSTALLER], env=env, capture_output=True, text=True, timeout=120)
        with open(os.path.join(self.data, "updates", "status.json")) as f:
            return done.returncode, json.load(f)

    def bundle(self, version, models=None, kind="pi"):
        built = self.shop.make(version, models=models, kind=kind)
        target = os.path.join(self.data, "updates", os.path.basename(built))
        os.replace(built, target)
        return target

    def where(self, name):
        return os.readlink(os.path.join(self.app, name))

    def test_an_update_is_installed_beside_the_old_one_and_the_device_switches_to_it(self):
        bundle = self.bundle("2026.12.1")
        Health.version = "2026.12.1"
        code, status = self.run_installer({"do": "install", "bundle": bundle})
        self.assertEqual((code, status["state"], status["version"]), (0, "installed", "2026.12.1"), status)
        self.assertEqual((self.where("current"), self.where("previous")), ("releases/2026.12.1", "releases/2026.11.20"))
        self.assertEqual(self.where("core"), "current/core")
        with open(os.path.join(self.app, "core", "companion", "VERSION")) as f:
            self.assertEqual(f.read().strip(), "2026.12.1")
        self.assertTrue(os.path.isfile(os.path.join(self.app, "core", "companion", "memory.py")), "the new core")
        self.assertTrue(os.access(os.path.join(self.app, "bin", "stage"), os.X_OK))
        self.assertTrue(os.path.isfile(os.path.join(self.app, "share", "vrma", "idle.vrma")))
        self.assertTrue(os.path.isfile(os.path.join(self.etc, "etc", "systemd", "system", "companion-update.path")))
        self.assertTrue(os.path.isfile(os.path.join(self.app, "updater", "companion-update.py")))
        self.assertFalse(os.path.exists(bundle), "the update file is removed once installed")
        with open(self.calls) as f:
            calls = f.read()
        self.assertIn("daemon-reload", calls)
        self.assertIn("restart companion-core companion-stage", calls)
        self.assertFalse(os.path.exists(os.path.join(self.data, "updates", "request.json")))

        # Going back, on the owner's request.
        Health.version = "2026.11.20"
        code, status = self.run_installer({"do": "rollback"})
        self.assertEqual((code, status["state"]), (0, "installed"), status)
        self.assertEqual((self.where("current"), self.where("previous")), ("releases/2026.11.20", "releases/2026.12.1"))

    def test_the_system_files_are_the_running_versions_own_going_forward_or_back(self):
        """A file the version before had and the new one does not is taken away (a service stopped and switched off
        first), a service new in it is switched on, one both have is left as it is; going back does the reverse."""
        installer = load_installer()
        # The card's first version, as a card installer leaves it, with its own list: one service that has been
        # taken out of the software since, and without one added since.
        first = os.path.join(self.app, "releases", "2026.11.20")
        os.makedirs(os.path.join(first, "system"))
        for part in ("core", "bin", "share"):
            os.rename(os.path.join(self.app, part), os.path.join(first, part))
            os.symlink(os.path.join("current", part), os.path.join(self.app, part))
        os.symlink(os.path.join("releases", "2026.11.20"), os.path.join(self.app, "current"))
        files = [e for e in installer.system_files_list("pi") if not e["path"].endswith("/companion-usb-dhcp.service")]
        files.append({"source": "companion-old.service", "path": "etc/systemd/system/companion-old.service",
                      "mode": 0o644, "enable": True})
        for entry in files:
            with open(os.path.join(first, "system", entry["source"]), "w") as f:
                f.write("[Unit]\nDescription=%s of the first version\n" % entry["source"])
        with open(os.path.join(first, "system", "files.json"), "w") as f:
            json.dump({"format": 1, "files": files}, f)
        units = os.path.join(self.etc, "etc", "systemd", "system")
        os.makedirs(units)
        old, dhcp = os.path.join(units, "companion-old.service"), os.path.join(units, "companion-usb-dhcp.service")
        with open(old, "w") as f:
            f.write("[Unit]\n")

        Health.version = "2026.12.1"
        code, status = self.run_installer({"do": "install", "bundle": self.bundle("2026.12.1")})
        self.assertEqual((code, status["state"]), (0, "installed"), status)
        self.assertFalse(os.path.exists(old), "taken away: the new version does not have it")
        self.assertTrue(os.path.isfile(dhcp), "new in this version")
        with open(self.calls) as f:
            calls = f.read().splitlines()
        os.remove(self.calls)
        self.assertIn("disable --now companion-old.service", calls)
        self.assertIn("enable --now companion-usb-dhcp.service", calls)
        self.assertFalse([c for c in calls if c.startswith(("enable", "disable")) and "companion-usb.service" in c],
                         "both have it: left as it is")
        self.assertTrue(os.path.isfile(os.path.join(self.app, "releases", "2026.12.1", "system", "files.json")))

        Health.version = "2026.11.20"
        code, status = self.run_installer({"do": "rollback"})
        self.assertEqual((code, status["state"]), (0, "installed"), status)
        self.assertTrue(os.path.isfile(old), "going back puts it back")
        self.assertFalse(os.path.exists(dhcp), "and takes away what only the newer version had")
        with open(self.calls) as f:
            calls = f.read().splitlines()
        self.assertIn("disable --now companion-usb-dhcp.service", calls)
        self.assertIn("enable --now companion-old.service", calls)

    def test_models_an_update_brings_are_put_where_the_device_keeps_them(self):
        models = os.path.join(self.dir.name, "models-src")
        os.makedirs(os.path.join(models, "meaning"))
        with open(os.path.join(models, "meaning", "model.safetensors"), "wb") as f:
            f.write(b"vectors")
        os.makedirs(os.path.join(self.data, "models", "stt"))
        bundle = self.bundle("2026.12.1", models=models)
        Health.version = "2026.12.1"
        code, status = self.run_installer({"do": "install", "bundle": bundle})
        self.assertEqual(status["state"], "installed", status)
        with open(os.path.join(self.data, "models", "meaning", "model.safetensors"), "rb") as f:
            self.assertEqual(f.read(), b"vectors")
        self.assertTrue(os.path.isdir(os.path.join(self.data, "models", "stt")), "the device's other models are left alone")
        self.assertFalse(os.path.exists(os.path.join(self.app, "releases", "2026.12.1", "models")), "kept once")

    def test_a_version_that_does_not_start_is_undone(self):
        bundle = self.bundle("2026.12.1")
        Health.version = "2026.11.20"                  # the old version still answers: the new one never came up
        code, status = self.run_installer({"do": "install", "bundle": bundle})
        self.assertEqual((code, status["state"]), (1, "rolled back"), status)
        self.assertIn("went back to 2026.11.20", status["message"])
        self.assertEqual(self.where("current"), "releases/2026.11.20")
        with open(os.path.join(self.app, "core", "companion", "VERSION")) as f:
            self.assertEqual(f.read().strip(), "2026.11.20")

    def test_an_update_cut_short_by_the_power_is_finished_or_undone_at_start(self):
        bundle = self.bundle("2026.12.1")
        Health.version = "2026.12.1"
        self.run_installer({"do": "install", "bundle": bundle})
        status_path = os.path.join(self.data, "updates", "status.json")
        old_release = os.path.realpath(os.path.join(self.app, "releases", "2026.11.20"))

        def power_cut(**status):
            with open(status_path, "w") as f:
                json.dump(dict({"state": "installing", "version": "2026.12.1", "previous": "2026.11.20",
                                "previous_release": old_release}, **status), f)

        def boot():
            env = dict(os.environ, COMPANION_APP=self.app, COMPANION_DATA=self.data, COMPANION_ETC=self.etc,
                       COMPANION_SYSTEMCTL=self.systemctl, COMPANION_HEALTH_WAIT="3", COMPANION_STAGE_WATCH="0",
                       COMPANION_HEALTH="http://127.0.0.1:%d/api/health" % self.server.server_address[1])
            subprocess.run([sys.executable, INSTALLER, "--boot"], env=env, capture_output=True, timeout=120)
            with open(status_path) as f:
                return json.load(f)
        power_cut()                                  # switched to the new version, then the power went
        self.assertEqual(boot()["state"], "installed", "it answers: the update is finished")
        power_cut()
        Health.version = "2026.11.20"                # switched, but the new version does not answer
        self.assertEqual(boot()["state"], "rolled back")
        self.assertEqual(self.where("current"), "releases/2026.11.20")
        power_cut()                                  # the power went before the switch
        status = boot()
        self.assertEqual(status["state"], "failed")
        self.assertIn("cut short", status["message"])
        os.remove(status_path)
        self.assertEqual(subprocess.run([sys.executable, INSTALLER, "--boot"], capture_output=True,
                                        env=dict(os.environ, COMPANION_APP=self.app, COMPANION_DATA=self.data)).returncode, 0,
                         "nothing to do on an ordinary start")

    def test_a_box_installs_box_updates_with_its_own_files_and_a_pi_refuses_them(self):
        bundle = self.bundle("2026.12.1", kind="tvbox")
        code, status = self.run_installer({"do": "install", "bundle": bundle})
        self.assertEqual((code, status["state"]), (1, "failed"), "a Pi refuses a TV box update")
        self.assertIn("not for this device", status["message"])
        self.assertFalse(os.path.islink(os.path.join(self.app, "current")), "nothing was changed")
        with open(os.path.join(self.app, "share", "update.json"), "w") as f:
            json.dump({"url": TV_ADDRESS, "product": "companion-tvbox"}, f)          # now it is a box
        Health.version = "2026.12.1"
        code, status = self.run_installer({"do": "install", "bundle": bundle})
        self.assertEqual((code, status["state"]), (0, "installed"), status)
        lib = os.path.join(self.etc, "usr", "local", "lib", "companion-tvbox")
        for name in ("companion-tvbox-screen", "companion-tvbox-install", "stage-in-weston", "check-on-box.sh"):
            self.assertTrue(os.access(os.path.join(lib, name), os.X_OK), name)
        dropin = os.path.join(self.etc, "etc", "systemd", "system", "companion-stage.service.d", "tvbox.conf")
        with open(dropin) as f:
            self.assertIn("ExecStartPre=+/usr/local/lib/companion-tvbox/companion-tvbox-screen", f.read())
        self.assertEqual(os.stat(dropin).st_mode & 0o777, 0o644)
        with open(os.path.join(self.app, "share", "update.json")) as f:
            self.assertEqual(json.load(f)["product"], "companion-tvbox", "still a box, looking in its own repository")
        pi_bundle = self.bundle("2026.12.2")
        code, status = self.run_installer({"do": "install", "bundle": pi_bundle})
        self.assertEqual((code, status["state"]), (1, "failed"), "and a box refuses a Pi update")

    def test_the_installer_checks_the_signature_itself(self):
        bundle = self.bundle("2026.12.1")
        _, stranger = make_key(self.dir.name, "stranger")
        with open(stranger, "rb") as src, open(os.path.join(self.app, "share", "update-key.pem"), "wb") as dst:
            dst.write(src.read())
        code, status = self.run_installer({"do": "install", "bundle": bundle})
        self.assertEqual((code, status["state"]), (1, "failed"))
        self.assertIn("not signed", status["message"])
        self.assertFalse(os.path.islink(os.path.join(self.app, "current")), "nothing was changed")
        elsewhere = os.path.join(self.dir.name, "companion-2026.12.1.update")
        os.replace(bundle, elsewhere)
        code, status = self.run_installer({"do": "install", "bundle": elsewhere})
        self.assertIn("not where updates are kept", status["message"])


if __name__ == "__main__":
    unittest.main()
