"""Tests for character packages."""
import io
import json
import os
import struct
import sys
import unittest
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from companion import package  # noqa: E402


def puppet_bytes(header=None):
    payload = json.dumps(header or {"meta": {"name": "x"}, "nodes": {"name": "Root"}}).encode()
    return package.PUPPET_MAGIC + struct.pack(">I", len(payload)) + payload + b"TEX_SECT\0\0\0\0"


def manifest(**extra):
    m = {"format": 1, "id": "aria", "name": "Aria", "kind": "puppet", "author": "test"}
    m.update(extra)
    return m


def good_files():
    return {"persona.md": "You are Aria.", "visual/puppet.inp": puppet_bytes(), "voice.json": "{}"}


def raw_zip(entries):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return io.BytesIO(out.getvalue())


class PackageTest(unittest.TestCase):
    def test_a_built_package_opens_with_its_parts(self):
        data = package.build(good_files(), manifest())
        p = package.open_package(io.BytesIO(data))
        self.assertEqual(p.id, "aria")
        self.assertEqual(p.kind, "puppet")
        self.assertEqual(p.persona, "You are Aria.")
        self.assertTrue(p.files["visual/puppet.inp"].startswith(package.PUPPET_MAGIC))

    def test_paths_that_escape_the_package_are_refused(self):
        for bad in ("../evil.json", "/etc/passwd", "visual\\puppet.inp", "visual/../../x.json"):
            entries = {"manifest.json": json.dumps(manifest()), "persona.md": "x", bad: "{}"}
            with self.assertRaises(package.PackageError, msg=bad):
                package.open_package(raw_zip(entries))

    def test_unknown_files_are_refused(self):
        entries = {"manifest.json": json.dumps(manifest()), "persona.md": "x",
                   "visual/puppet.inp": puppet_bytes(), "run.sh": "rm -rf /"}
        with self.assertRaises(package.PackageError) as e:
            package.open_package(raw_zip(entries))
        self.assertIn("run.sh", str(e.exception))

    def test_api_keys_anywhere_are_refused(self):
        for name, text in (("voice.json", '{"api_key": "abcd1234efgh5678"}'),
                           ("persona.md", "my key is sk-proj-ABCDEFGHIJKLMNOPQRSTUVWX"),
                           ("behaviour.json", '{"note": "xi-api-key: 0123456789abcdef0123"}')):
            files = good_files()
            files[name] = text
            with self.assertRaises(package.PackageError, msg=name):
                package.build(files, manifest())
        files = good_files()
        files["visual/puppet.inp"] = puppet_bytes({"nodes": {}, "meta": {"note": "sk-ant-api03-AAAAAAAAAAAAAAAAAAAAAAAA"}})
        with self.assertRaises(package.PackageError):
            package.build(files, manifest())

    def test_a_package_needs_its_manifest_persona_and_visual(self):
        with self.assertRaises(package.PackageError):
            package.open_package(raw_zip({"persona.md": "x"}))
        with self.assertRaises(package.PackageError):
            package.build({"persona.md": "x"}, manifest())
        with self.assertRaises(package.PackageError):
            package.build({"visual/puppet.inp": puppet_bytes()}, manifest())

    def test_bad_manifests_are_explained(self):
        for bad in (manifest(format=2), manifest(id="Bad Id!"), manifest(name=""), manifest(kind="vrm"),
                    manifest(capabilities={"blink": "yes"})):
            with self.assertRaises(package.PackageError):
                package.build(good_files(), bad)

    def test_damaged_puppets_and_pictures_are_refused(self):
        files = good_files()
        files["visual/puppet.inp"] = b"NOTAPUPPET"
        with self.assertRaises(package.PackageError):
            package.build(files, manifest())
        files = good_files()
        files["preview.png"] = b"\x89PNG not really"
        with self.assertRaises(package.PackageError):
            package.build(files, manifest())

    def test_a_zip_bomb_is_refused(self):
        entries = {"manifest.json": json.dumps(manifest()), "persona.md": "x" * 200000,
                   "visual/puppet.inp": puppet_bytes()}
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in entries.items():
                z.writestr(name, data)
        with self.assertRaises(package.PackageError) as e:
            package.open_package(io.BytesIO(out.getvalue()))
        self.assertIn("compressed", str(e.exception))

    def test_not_a_zip(self):
        with self.assertRaises(package.PackageError):
            package.open_package(io.BytesIO(b"hello"))

    def test_slug(self):
        self.assertEqual(package.slug("Alice the Knight!"), "alice-the-knight")
        self.assertEqual(package.slug("???"), "character")


def lite_bytes(index=None, block=b"\0" * 16, version=1):
    """A Lite puppet file (docs/40-lite-puppet-format.md): header, JSON index, data block."""
    text = json.dumps(index if index is not None else {"format": 1, "parts": []}).encode()
    text += b" " * ((-(16 + len(text))) % 16)
    return b"LPUP" + struct.pack("<III", version, len(text), len(block)) + text + block


class LitePackageTest(unittest.TestCase):
    def test_a_package_carries_lites_copy_beside_the_puppet(self):
        files = dict(good_files(), **{"visual/lite.lpup": lite_bytes()})
        p = package.open_package(io.BytesIO(package.build(files, manifest())))
        self.assertTrue(p.files["visual/lite.lpup"].startswith(b"LPUP"))

    def test_a_damaged_or_secret_bearing_lite_copy_is_refused(self):
        good = lite_bytes()
        for bad, words in ((b"NOPE" + good[4:], "not a Lite puppet"), (good[:-4], "do not add up"),
                           (lite_bytes(version=2), "format 2"), (good[:16] + b"x" + good[17:], "not readable"),
                           (lite_bytes({"format": 1}), "no puppet"),
                           (lite_bytes({"format": 1, "parts": [], "name": "sk-ant-" + "a" * 30}), "API key")):
            files = dict(good_files(), **{"visual/lite.lpup": bad})
            with self.assertRaisesRegex(package.PackageError, words):
                package.build(files, manifest())


def live2d_files(**changes):
    """A Live2D-format model as the studio writes it: index, model file, a texture, physics and a motion."""
    png = io.BytesIO()
    from PIL import Image
    Image.new("RGBA", (4, 4), (255, 0, 0, 255)).save(png, "PNG")
    refs = {"Moc": "model.moc3", "Textures": ["textures/00_face.png"], "Physics": "model.physics3.json",
            "DisplayInfo": "model.cdi3.json", "Motions": {"Idle": [{"File": "motions/model.idle.motion3.json"}]}}
    refs.update(changes)
    return {
        "visual/live2d/model.model3.json": json.dumps({"Version": 3, "FileReferences": refs}),
        "visual/live2d/model.moc3": b"MOC3\x01" + b"\0" * 123,
        "visual/live2d/model.physics3.json": "{}",
        "visual/live2d/model.cdi3.json": "{}",
        "visual/live2d/motions/model.idle.motion3.json": "{}",
        "visual/live2d/textures/00_face.png": png.getvalue(),
    }


class Live2DPackageTest(unittest.TestCase):
    def test_a_package_can_carry_both_formats(self):
        files = good_files()
        files.update(live2d_files())
        pkg = package.open_package(io.BytesIO(package.build(files, manifest())))
        self.assertIn("visual/live2d/model.moc3", pkg.files)
        self.assertIn("visual/puppet.inp", pkg.files)

    def test_a_live2d_format_model_alone_is_a_puppet(self):
        files = {"persona.md": "You are Aria.", "voice.json": "{}"}
        files.update(live2d_files())
        package.open_package(io.BytesIO(package.build(files, manifest())))

    def test_the_index_must_name_only_files_that_are_there(self):
        for refs, why in (({"Textures": ["textures/missing.png"]}, "not in the package"),
                          ({"Physics": "../../persona.md"}, "outside the model"),
                          ({"Moc": "other.moc3"}, "model.moc3"),
                          ({"Motions": ["not", "a", "map"]}, "laid out")):
            files = good_files()
            files.update(live2d_files(**refs))
            with self.assertRaises(package.PackageError) as e:
                package.build(files, manifest())
            self.assertIn(why, str(e.exception))

    def test_damaged_or_secret_bearing_model_files_are_refused(self):
        for moc, why in ((b"NOPE" + b"\0" * 124, "not a valid .moc3"),
                         (b"MOC3\x01" + b"\0" * 20 + b"sk-ant-" + b"a" * 40 + b"\0" * 60, "API key")):
            files = good_files()
            files.update(live2d_files())
            files["visual/live2d/model.moc3"] = moc
            with self.assertRaises(package.PackageError) as e:
                package.build(files, manifest())
            self.assertIn(why, str(e.exception))

    def test_other_files_beside_the_model_are_refused(self):
        files = good_files()
        files.update(live2d_files())
        files["visual/live2d/run.sh"] = "echo hi"
        with self.assertRaises(package.PackageError):
            package.build(files, manifest())


if __name__ == "__main__":
    unittest.main()


def model_folder_zip(refs_changes=None, extra=None, top="Aria Model/"):
    """A Live2D-format model folder zipped the way models for VTube Studio are shared, with the
    extra files such folders often hold (sounds, user data, a program's own settings)."""
    png = io.BytesIO()
    from PIL import Image
    Image.new("RGBA", (4, 4), (0, 0, 255, 255)).save(png, "PNG")
    refs = {"Moc": "aria.moc3", "Textures": ["aria.4096/texture_00.png"], "Physics": "aria.physics3.json",
            "Pose": "aria.pose3.json", "DisplayInfo": "aria.cdi3.json",
            "Expressions": [{"Name": "Smile", "File": "expressions/smile.exp3.json"}],
            "Motions": {"Idle": [{"File": "motions/idle.motion3.json", "Sound": "sounds/hello.wav", "FadeInTime": 0.5}],
                        "TapBody": [{"File": "./motions/idle.motion3.json"}]},
            "UserData": "aria.userdata3.json"}
    refs.update(refs_changes or {})
    index = {"Version": 3, "FileReferences": refs,
             "Groups": [{"Target": "Parameter", "Name": "EyeBlink", "Ids": ["ParamEyeLOpen", "ParamEyeROpen"]}]}
    entries = {
        top + "aria.model3.json": json.dumps(index),
        top + "aria.moc3": b"MOC3\x04" + b"\0" * 123,
        top + "aria.4096/texture_00.png": png.getvalue(),
        top + "aria.physics3.json": "{}",
        top + "aria.pose3.json": "{}",
        top + "aria.cdi3.json": "\ufeff{}",
        top + "expressions/smile.exp3.json": "{}",
        top + "motions/idle.motion3.json": "{}",
        top + "sounds/hello.wav": b"RIFF" + b"\0" * 40,
        top + "aria.userdata3.json": "{}",
        top + "aria.vtube.json": "{}",
        "__MACOSX/Aria Model/._aria.model3.json": b"\0\x05\x16\x07",
    }
    entries.update(extra or {})
    return raw_zip(entries).getvalue()


class Live2DImportTest(unittest.TestCase):
    def test_a_model_folder_becomes_a_character(self):
        data = model_folder_zip()
        self.assertTrue(package.is_live2d_zip(data))
        self.assertFalse(package.is_live2d_zip(package.build(good_files(), manifest())))
        pkg = package.open_package(io.BytesIO(package.from_live2d_zip(io.BytesIO(data), name="Aria")))
        self.assertEqual((pkg.id, pkg.manifest["name"], pkg.kind), ("aria", "Aria", "puppet"))
        self.assertEqual(pkg.manifest["capabilities"], {"blink": True, "speak": False})
        self.assertIn("Aria", pkg.persona)
        live2d = sorted(n for n in pkg.files if n.startswith("visual/live2d/"))
        self.assertEqual(live2d, [
            "visual/live2d/expressions/Smile.exp3.json", "visual/live2d/model.cdi3.json",
            "visual/live2d/model.moc3", "visual/live2d/model.model3.json", "visual/live2d/model.physics3.json",
            "visual/live2d/model.pose3.json", "visual/live2d/motions/idle.motion3.json",
            "visual/live2d/textures/00.png"])
        self.assertFalse(any("sound" in n or "userdata" in n or "vtube" in n for n in pkg.files),
                         "sounds, user data and other programs' settings are left out")
        refs = pkg.json(package.LIVE2D_MODEL)["FileReferences"]
        self.assertEqual(refs["Textures"], ["textures/00.png"])
        self.assertEqual(refs["Motions"]["Idle"], [{"FadeInTime": 0.5, "File": "motions/idle.motion3.json"}])
        self.assertEqual(refs["Motions"]["TapBody"], [{"File": "motions/idle.motion3.json"}], "one copy of a shared motion")
        self.assertNotIn("UserData", refs)
        self.assertEqual(pkg.json(package.LIVE2D_MODEL)["Groups"][0]["Name"], "EyeBlink")
        self.assertEqual(pkg.files["visual/live2d/model.cdi3.json"], b"{}", "a byte-order mark is removed")

    def test_emotions_are_matched_to_expressions_by_their_names(self):
        self.assertEqual(package.guess_emotions(["F01", "Smile", "Angry2", "blush_face", "Thinking"]),
                         {"happy": "Smile", "angry": "Angry2", "embarrassed": "blush_face", "thinking": "Thinking"})
        self.assertEqual(package.guess_emotions(["F01", "F02"]), {}, "names that say nothing are left to the owner")
        pkg = package.open_package(io.BytesIO(package.from_live2d_zip(io.BytesIO(model_folder_zip()))))
        self.assertEqual(pkg.json("visual/emotions.json"), {"happy": "Smile"})

    def test_the_name_defaults_to_the_model_file(self):
        pkg = package.open_package(io.BytesIO(package.from_live2d_zip(io.BytesIO(model_folder_zip()))))
        self.assertEqual(pkg.manifest["name"], "aria")

    def test_unusable_or_unsafe_model_folders_are_refused(self):
        cases = {
            "no model": raw_zip({"readme.txt": "hello"}).getvalue(),
            "two models": model_folder_zip(extra={"Other/other.model3.json": json.dumps({"FileReferences": {}})}),
            "escaping texture": model_folder_zip({"Textures": ["../../etc/secret.png"]}),
            "absolute moc": model_folder_zip({"Moc": "/etc/passwd"}),
            "missing file": model_folder_zip({"Physics": "nowhere.physics3.json"}),
            "not a png": model_folder_zip({"Textures": ["aria.moc3"]}),
            "no textures": model_folder_zip({"Textures": []}),
            "bad index": raw_zip({"m/m.model3.json": "not json"}).getvalue(),
            "bad motions": model_folder_zip({"Motions": {"Idle": "motions/idle.motion3.json"}}),
            "not a moc3": model_folder_zip(extra={"Aria Model/aria.moc3": b"PK" + b"\0" * 100}),
        }
        for label, data in cases.items():
            with self.assertRaises(package.PackageError, msg=label):
                package.from_live2d_zip(io.BytesIO(data))

    def test_links_inside_the_zip_are_refused(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("m/m.model3.json", json.dumps({"FileReferences": {"Moc": "m.moc3", "Textures": ["t.png"]}}))
            link = zipfile.ZipInfo("m/m.moc3")
            link.external_attr = (0o120777 << 16)
            z.writestr(link, "/etc/passwd")
        with self.assertRaises(package.PackageError):
            package.from_live2d_zip(io.BytesIO(out.getvalue()))


class InochiImportTest(unittest.TestCase):
    """An Inochi2D puppet its owner rigged (Inochi Creator), added on its own."""

    def test_a_puppet_becomes_a_character_with_its_name_artist_terms_and_abilities(self):
        header = {"meta": {"name": "Mochi", "artist": "Rin", "rigger": "Kai", "copyright": "(c) Rin 2026",
                           "licenseURL": "https://example.org/terms", "rights": {"allow_commercial": False}},
                  "nodes": {"name": "Root"},
                  "param": [{"name": "Head:: Yaw-Pitch"}, {"name": "Eye:: Left:: Blink"}, {"name": "Mouth:: Open"}]}
        data = puppet_bytes(header)
        self.assertTrue(package.is_inochi(data))
        self.assertFalse(package.is_inochi(b"PK\x03\x04 a zip"))
        pkg = package.open_package(io.BytesIO(package.from_inochi(data)))
        m = pkg.manifest
        self.assertEqual((m["id"], m["name"], m["author"]), ("mochi", "Mochi", "Rin, Kai"))
        self.assertIn("Not for commercial use", m["licence"])
        self.assertIn("https://example.org/terms", m["licence"])
        self.assertEqual(m["capabilities"], {"blink": True, "speak": True, "head_turn": True, "arm_left": False,
                                             "arm_right": False})
        self.assertEqual(pkg.files["visual/puppet.inp"], data)
        self.assertIn("You are Mochi", pkg.files["persona.md"].decode())
        self.assertEqual(package.open_package(io.BytesIO(package.from_inochi(data, name="Pip"))).manifest["name"], "Pip")
        live2d_names = puppet_bytes({"meta": {}, "nodes": {}, "param": [{"name": "ParamAngleX"}, {"name": "ParamEyeLOpen"},
                                                                       {"name": "ParamMouthOpenY"}, {"name": "ParamArmLA"}]})
        caps = package.open_package(io.BytesIO(package.from_inochi(live2d_names))).manifest["capabilities"]
        self.assertEqual((caps["head_turn"], caps["blink"], caps["speak"], caps["arm_left"]), (True, True, True, True))

    def test_a_damaged_puppet_or_one_with_a_key_is_refused(self):
        for bad in (package.PUPPET_MAGIC + b"\x00\x00\x00\x10{", puppet_bytes({"meta": {}}),
                    puppet_bytes({"meta": {"name": "sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"}, "nodes": {}})):
            with self.assertRaises(package.PackageError):
                package.from_inochi(bad)
