"""Tests for lite_export.py, Lite's copy of the puppet, on the made-up test character (lite_fixture.py)."""
import io
import json
import math
import os
import struct
import unittest

import numpy as np

import lite_export as X
import lite_fixture
import live2d_export
import refine

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "lite")


def read(name):
    with open(os.path.join(FIXTURE, name), "rb") as f:
        return f.read()


class ExportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inp = lite_fixture.build()
        cls.small, cls.report = X.export(cls.inp, name="fixture")
        cls.exact, _ = X.export(cls.inp, name="fixture", exact=True, check=False)
        cls.puppet = live2d_export.Puppet(cls.inp)
        cls.lite = X.LitePuppet(cls.small)

    def test_it_moves_exactly_like_the_standard_puppet(self):
        check = self.report["check"]
        self.assertLess(check["max_px"], 0.01, check)
        self.assertEqual(check["max_opacity"], 0.0)

    def test_every_part_and_setting_is_kept(self):
        self.assertEqual([p["name"] for p in self.lite.parts], [p.name for p in self.puppet.parts])
        self.assertEqual([p["name"] for p in self.lite.params], [p.name for p in self.puppet.params])
        self.assertEqual(self.report["points"], sum(len(p.verts) for p in self.puppet.parts))

    def test_parts_are_drawn_back_to_front(self):
        names = [self.lite.parts[i]["name"] for i in self.lite.index["order"]]
        self.assertEqual(names[0], "10_torso")
        self.assertEqual(names[-1], "80_hair_front")
        self.assertLess(names.index("20_hair_back"), names.index("24_face_base"))

    def test_keys_that_move_nothing_are_not_stored(self):
        face = next(p for p in self.lite.parts if p["name"] == "24_face_base")
        turn = next(d for d in face["deforms"] if self.lite.params[d["param"]]["name"] == "ParamAngleX")
        self.assertEqual(turn["keys"][1], -1)          # the middle key: the head facing forward
        self.assertGreater(min(turn["keys"][0], turn["keys"][2]), -1)

    def test_the_hair_pendulums_are_kept_with_their_settings(self):
        driven = {self.lite.params[p["param"]]["name"]: p for p in self.lite.index["pendulums"]}
        self.assertEqual(set(driven), {"ParamHairFront", "ParamHairBack"})
        self.assertEqual(driven["ParamHairFront"]["model"], "rigid")
        self.assertEqual(driven["ParamHairBack"]["length"], 204.0)
        anchor = self.lite.nodes[self.lite.nodes[driven["ParamHairFront"]["node"]]["parent"]]
        self.assertEqual({self.lite.params[m["param"]]["name"] for m in anchor["moves"]}, {"ParamAngleX", "ParamAngleZ"})

    def test_pictures_are_cut_to_what_each_mesh_uses_and_still_match(self):
        source = X.LitePuppet(self.exact)
        for mine, part in zip(source.parts, self.puppet.parts):
            texture = source.index["textures"][mine["texture"]]
            with __import__("PIL.Image").Image.open(io.BytesIO(self.puppet.textures[part.texture][1])) as im:
                whole = X.premultiplied(np.asarray(im.convert("RGBA")))
            self.assertLessEqual(texture["width"], whole.shape[1])
            uvs = np.frombuffer(source.data, "<f4", mine["points"] * 2, mine["uvs"]).reshape(-1, 2)
            self.assertTrue((uvs >= 0).all() and (uvs <= 1).all(), part.name)
            # The texel each point samples is the same in the crop as in the whole picture.
            crop = source.picture(mine)
            at = np.clip((uvs * (crop.shape[1], crop.shape[0])).astype(int), 0, (crop.shape[1] - 1, crop.shape[0] - 1))
            was = np.clip((part.uvs * (whole.shape[1], whole.shape[0])).astype(int), 0,
                          (whole.shape[1] - 1, whole.shape[0] - 1))
            same = (crop[at[:, 1], at[:, 0]].astype(int) - whole[was[:, 1], was[:, 0]].astype(int))
            self.assertLessEqual(np.abs(same).max(), 1, part.name)

    def test_small_pictures_stay_close_to_the_originals(self):
        exact, small = X.LitePuppet(self.exact), self.lite
        for a, b in zip(exact.parts, small.parts):
            original, packed = exact.picture(a), small.picture(b)
            self.assertEqual(original.shape, packed.shape)
            self.assertGreaterEqual(X.psnr(packed, original, original[..., 3] > 0), X.PALETTE_PSNR - 3.5, a["name"])
        self.assertLess(len(self.small), len(self.exact) / 2)

    def test_too_fine_pictures_are_reduced_and_still_line_up(self):
        coarse, report = X.export(self.inp, exact=True, density=0.5, check=False)
        self.assertLess(report["texels"], X.LitePuppet(self.exact).index["textures"][0]["width"] * 10_000)
        lite = X.LitePuppet(coarse)
        torso = lite.parts[0]
        texture = lite.index["textures"][torso["texture"]]
        self.assertLess(texture["width"], X.LitePuppet(self.exact).index["textures"][0]["width"])
        uvs = np.frombuffer(lite.data, "<f4", torso["points"] * 2, torso["uvs"]).reshape(-1, 2)
        self.assertTrue((uvs >= 0).all() and (uvs <= 1).all())

    def test_what_lite_does_not_draw_is_refused(self):
        data, rest = refine.read_puppet(self.inp)

        def first_part(node):
            if node.get("type") == "Part":
                return node
            for child in node.get("children") or []:
                found = first_part(child)
                if found:
                    return found
        for change, words in ((lambda p: p.update(masks=[{"source": 3, "mode": "Mask"}]), "mask"),
                              (lambda p: p.update(blend_mode="Multiply"), "blends"),
                              (lambda p: p.update(tint=[1.0, 0.5, 0.5]), "tinted"),
                              (lambda p: p.update(pinToMesh=True), "pinned")):
            copy = json.loads(json.dumps(data))
            change(first_part(copy["nodes"]))
            with self.assertRaisesRegex(ValueError, words):
                X.export(refine.write_puppet(copy, rest), check=False)


class FormatTest(unittest.TestCase):
    def test_a_file_reads_back(self):
        index, block = X.read(read("fixture-small.lpup"))
        self.assertEqual(index["format"], 1)
        self.assertEqual(len(block) % X.ALIGN, 0)

    def test_damaged_files_are_refused(self):
        good = read("fixture-small.lpup")
        for bad, words in ((b"NOPE" + good[4:], "not a Lite puppet"), (good[:-16], "do not add up"),
                           (good[:4] + struct.pack("<I", 2) + good[8:], "format 2"), (good[:10], "too short")):
            with self.assertRaisesRegex(ValueError, words):
                X.read(bad)

    def test_palettes_keep_transparent_texels_transparent(self):
        rgba = np.zeros((8, 8, 4), np.uint8)
        rgba[2:6, 2:6] = (100, 50, 25, 200)
        rgba[3, 3] = (10, 10, 10, 20)
        encoding, planes, palette, _ = X.encode_picture(X.premultiplied(rgba))
        self.assertEqual(encoding, "p8")
        palette = np.frombuffer(palette, np.uint8).reshape(-1, 4)
        self.assertEqual(palette[0].tolist(), [0, 0, 0, 0])
        indices = np.frombuffer(planes[0], np.uint8).reshape(8, 8)
        self.assertTrue((indices[rgba[..., 3] == 0] == 0).all())
        self.assertTrue((palette[:, :3] <= palette[:, 3:4]).all())

    def test_16_bit_colour_is_never_brighter_than_its_opacity(self):
        rng = np.random.default_rng(5)
        rgba = rng.integers(0, 256, (64, 64, 4), dtype=np.uint8)
        rgba = X.premultiplied(rgba)
        back = X.from_565(X.to_565(rgba), rgba[..., 3])
        self.assertTrue((back[..., :3] <= back[..., 3:4]).all())
        self.assertLessEqual(np.abs(back.astype(int) - rgba.astype(int)).max(), 8)

    def test_widening_repeats_the_top_bits(self):
        self.assertEqual(X.widen(31, 5).tolist(), 255)
        self.assertEqual(X.widen(0, 5).tolist(), 0)
        self.assertEqual(X.widen(63, 6).tolist(), 255)
        self.assertEqual(X.widen(16, 5).tolist(), 16 << 3 | 16 >> 2)


class FixtureTest(unittest.TestCase):
    """The files Lite's tests read must agree with this exporter and with each other."""

    @classmethod
    def setUpClass(cls):
        cls.expected = json.loads(read("expected.json"))
        cls.lite = X.LitePuppet(read("fixture.lpup"))
        cls.puppet = live2d_export.Puppet(read("fixture.inp"))

    def test_the_poses_are_where_the_standard_puppet_puts_them(self):
        by_name = {p["name"]: p for p in self.lite.parts}
        for pose in self.expected["poses"]:
            values = dict(self.lite.defaults(), **pose["set"])
            for name, want in pose["parts"].items():
                got = self.lite.world(by_name[name], values).ravel()
                self.assertLess(np.abs(got - np.array(want["points"])).max(), 0.01, (pose["name"], name))
                self.assertAlmostEqual(self.lite.opacity(by_name[name], values), want["opacity"], places=5)

    def test_the_hair_physics_gives_the_recorded_settings(self):
        record = self.expected["physics"]
        physics = X.Physics(self.lite)
        for value, want in zip(record["ParamAngleX"], record["outputs"]):
            got = physics.step(dict(self.lite.defaults(), ParamAngleX=value), record["dt"])
            for name, number in want.items():
                self.assertAlmostEqual(got[name], number, places=4)

    def test_the_hair_swings_against_a_turn_and_settles(self):
        outputs = [o["ParamHairFront"] for o in self.expected["physics"]["outputs"]]
        turns = self.expected["physics"]["ParamAngleX"]
        self.assertAlmostEqual(outputs[0], 0.0, places=6)
        swing = max(range(30), key=lambda i: abs(outputs[i]))
        self.assertGreater(abs(outputs[swing]), 0.05)
        # The bob trails the moving anchor: behind it, which Inox2D's angle (atan2(-x, y)) gives the turn's sign.
        self.assertGreater(outputs[swing] * (turns[swing] - turns[0]), 0, "the hair trails the turn")
        self.assertLess(abs(outputs[-1]), 0.01, "still again once the head stops")

    def test_the_standard_stages_frames_cover_every_pose(self):
        frames = json.loads(read("frames.json"))
        self.assertEqual([f["pose"] for f in frames["frames"]], [p["name"] for p in self.expected["poses"]])
        for f in frames["frames"]:
            self.assertTrue(os.path.exists(os.path.join(FIXTURE, f["file"])))
        self.assertEqual(frames["by_physics"], ["ParamHairBack", "ParamHairFront"])

    def test_the_small_copy_is_the_same_character(self):
        small = X.LitePuppet(read("fixture-small.lpup"))
        values = dict(self.lite.defaults(), ParamAngleX=13.0, ParamEyeLOpen=0.2)
        for a, b in zip(self.lite.parts, small.parts):
            self.assertLess(np.abs(self.lite.world(a, values) - small.world(b, values)).max(), 1e-6)


class PhysicsTest(unittest.TestCase):
    def test_a_rigid_pendulum_hangs_still_at_rest(self):
        lite = X.LitePuppet(read("fixture.lpup"))
        physics = X.Physics(lite)
        for _ in range(30):
            out = physics.step(lite.defaults(), 1 / 60)
        self.assertTrue(all(abs(v) < 1e-9 for v in out.values()))

    def test_runge_kutta_refuses_a_step_that_is_not_finite(self):
        self.assertEqual(X.runge_kutta((1.0, 2.0), lambda a, b: (math.inf, 0.0), 0.01), (1.0, 2.0))
        x, v = X.runge_kutta((0.0, 1.0), lambda a, b: (b, 0.0), 0.5)
        self.assertAlmostEqual(x, 0.5)


if __name__ == "__main__":
    unittest.main()
