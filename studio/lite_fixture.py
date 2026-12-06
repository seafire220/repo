#!/usr/bin/env python3
"""A small made-up character for Lite's tests, and what Lite must make of it.

    lite_fixture.py OUT_DIR

It is drawn here from plain shapes (nobody's art) and rigged the way the studio rigs a character: a body that
turns, leans and breathes, a head whose parts move by different amounts when it turns, nods and tilts, eyes that
close, a mouth that opens, an arm that swings, and hair on pendulums that follow the head. Writes:

  fixture.inp         the character as an Inochi2D puppet, as Standard plays it
  fixture.lpup        Lite's copy with every picture in 32 bits (for checking Lite's drawing)
  fixture-small.lpup  Lite's copy as Character Studio makes it (pictures in 256 colours or 16 bits)
  expected.json       where each part's points are and how opaque it is in a set of poses (Inox2D's rule,
                      live2d_export.Puppet), and what the hair pendulums give while the head turns back and forth
                      (lite_export.Physics, Inox2D's physics)

The files are kept in studio/fixtures/lite/ and copied to Lite's repository, whose tests read them.
"""
import io
import json
import math
import os
import struct
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

import lite_export
import live2d_export
import refine

DENSITY = 1.0                  # texels per unit in the drawings
SUPER = 3                      # drawn this many times larger, then reduced: smooth edges
STEP = 12.0                    # units between mesh points
PHYSICS_DT = 1.0 / 60.0
PHYSICS_FRAMES = 240

# Named poses for the checks; anything not named stays at its default.
POSES = [
    ("rest", {}),
    ("turn left", {"ParamAngleX": -30.0}), ("turn right", {"ParamAngleX": 30.0}),
    ("nod up", {"ParamAngleY": 30.0}), ("nod down", {"ParamAngleY": -30.0}),
    ("tilt", {"ParamAngleZ": 20.0}),
    ("blink", {"ParamEyeLOpen": 0.0, "ParamEyeROpen": 0.0}),
    ("half blink", {"ParamEyeLOpen": 0.5, "ParamEyeROpen": 0.5}),
    ("mouth open", {"ParamMouthOpenY": 1.0}),
    ("smile", {"ParamMouthForm": 1.0, "ParamMouthOpenY": 0.4}),
    ("body lean", {"ParamBodyAngleZ": 10.0}),
    ("body turn", {"ParamBodyAngleX": 10.0, "ParamBodyAngleY": -6.0}),
    ("arm out", {"ParamArmLA": 10.0}),
    ("hair sway", {"ParamHairFront": 1.0, "ParamHairBack": -0.7}),
    ("breathe in", {"ParamBreath": 1.0}),
    ("all at once", {"ParamAngleX": 17.0, "ParamAngleY": -11.0, "ParamAngleZ": 7.0, "ParamEyeLOpen": 0.3,
                     "ParamMouthOpenY": 0.6, "ParamBodyAngleZ": -4.0, "ParamBodyAngleX": 5.0, "ParamArmLA": -6.0,
                     "ParamHairFront": -0.5, "ParamBreath": 0.5}),
]

SKIN, SKIN_DARK = (250, 222, 200), (214, 170, 150)
HAIR, HAIR_DARK = (120, 70, 150), (70, 38, 96)
CLOTH, CLOTH_DARK = (64, 120, 200), (30, 62, 120)


class Ids:
    def __init__(self):
        self.next = 1

    def __call__(self):
        self.next += 1
        return self.next


def drawing(box, paint):
    """A part's picture: paint(draw, size, scale) draws it at SUPER times the size, then it is reduced."""
    w = max(4, int(round((box[2] - box[0]) * DENSITY)))
    h = max(4, int(round((box[3] - box[1]) * DENSITY)))
    big = Image.new("RGBA", (w * SUPER, h * SUPER), (0, 0, 0, 0))
    paint(ImageDraw.Draw(big), big.size, DENSITY * SUPER, big)
    return big.resize((w, h), Image.LANCZOS)


def gradient_fill(image, mask, top, bottom):
    """Fill the mask's area with a top-to-bottom gradient."""
    w, h = image.size
    t = np.linspace(0.0, 1.0, h)[:, None, None]
    colours = (1 - t) * np.array(top, float) + t * np.array(bottom, float)
    rgb = np.broadcast_to(colours, (h, w, 3)).astype(np.uint8)
    layer = Image.fromarray(np.dstack([rgb, np.asarray(mask)]), "RGBA")
    image.alpha_composite(layer)


def mesh(box, step=STEP):
    """A grid of points over a box: (verts, uvs, indices) as the puppet stores them."""
    x0, y0, x1, y1 = box
    xs = np.linspace(x0, x1, max(2, int(math.ceil((x1 - x0) / step)) + 1))
    ys = np.linspace(y0, y1, max(2, int(math.ceil((y1 - y0) / step)) + 1))
    verts, uvs = [], []
    for y in ys:
        for x in xs:
            verts += [float(x), float(y)]
            uvs += [float((x - x0) / (x1 - x0)), float((y - y0) / (y1 - y0))]
    n, indices = len(xs), []
    for r in range(len(ys) - 1):
        for c in range(n - 1):
            a = r * n + c
            indices += [a, a + 1, a + n, a + 1, a + n + 1, a + n]
    return verts, uvs, indices


def node(ids, name, trans, children, kind="Node", **extra):
    out = {"uuid": ids(), "name": name, "type": kind, "enabled": True, "zsort": 0.0,
           "transform": {"trans": [float(trans[0]), float(trans[1]), 0.0], "rot": [0.0, 0.0, 0.0], "scale": [1.0, 1.0]},
           "lockToRoot": False, "pinToMesh": False, "children": children}
    out.update(extra)
    return out


def part(ids, name, box, texture):
    verts, uvs, indices = mesh(box)
    out = node(ids, name, (0, 0), [], "Part")
    out.update({"zsort": -float(name[:2]), "mesh": {"verts": verts, "uvs": uvs, "indices": indices, "origin": [0.0, 0.0]},
                "textures": [texture, 4294967295, 4294967295], "blend_mode": "Normal", "tint": [1.0, 1.0, 1.0],
                "screenTint": [0.0, 0.0, 0.0], "emissionStrength": 1.0, "mask_threshold": 0.5, "opacity": 1.0})
    return out


def points(p):
    return np.array(p["mesh"]["verts"], float).reshape(-1, 2)


def binding(target, kind, per_key):
    return {"node": target["uuid"], "param_name": kind, "values": [[v] for v in per_key],
            "isSet": [[True] for _ in per_key], "interpolate_mode": "Linear"}


def deform(target, offsets):
    """offsets: one (n, 2) array per key."""
    return binding(target, "deform", [np.round(np.asarray(o, float), 4).tolist() for o in offsets])


def param(ids, name, lo, hi, default, axis, bindings):
    return {"uuid": ids(), "name": name, "is_vec2": False, "min": [lo, 0.0], "max": [hi, 0.0],
            "defaults": [default, 0.0], "axis_points": [axis, [0.0]], "merge_mode": "Additive", "bindings": bindings}


def build():
    """The puppet's bytes."""
    ids = Ids()
    pictures = []

    def picture(box, paint):
        pictures.append(drawing(box, paint))
        return len(pictures) - 1

    # Boxes in each part's own node's units: the body node sits at the hips, the head node at the chin.
    def torso_paint(d, size, s, im):
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((6 * s, 4 * s, size[0] - 6 * s, size[1] - 1), radius=30 * s, fill=255)
        gradient_fill(im, mask, CLOTH, CLOTH_DARK)
        d.line((size[0] / 2, 20 * s, size[0] / 2, size[1]), fill=CLOTH_DARK + (255,), width=int(3 * s))
        d.ellipse((size[0] / 2 - 22 * s, 0, size[0] / 2 + 22 * s, 26 * s), fill=SKIN + (255,))

    def neck_paint(d, size, s, im):
        d.rectangle((0, 0, size[0], size[1]), fill=SKIN_DARK + (255,))

    def arm_paint(d, size, s, im):
        d.rounded_rectangle((2 * s, 0, size[0] - 2 * s, size[1] - 2 * s), radius=18 * s, fill=CLOTH + (255,),
                            outline=CLOTH_DARK + (255,), width=int(3 * s))
        d.ellipse((4 * s, size[1] - 36 * s, size[0] - 4 * s, size[1] - 2 * s), fill=SKIN + (255,))

    def face_paint(d, size, s, im):
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).ellipse((3 * s, 3 * s, size[0] - 3 * s, size[1] - 3 * s), fill=255)
        gradient_fill(im, mask, SKIN, SKIN_DARK)
        ImageDraw.Draw(im).ellipse((3 * s, 3 * s, size[0] - 3 * s, size[1] - 3 * s), outline=(120, 80, 70, 255),
                                   width=int(2 * s))

    def eye_paint(d, size, s, im):
        d.ellipse((1 * s, 1 * s, size[0] - 1 * s, size[1] - 1 * s), fill=(255, 255, 255, 255),
                  outline=(40, 30, 40, 255), width=int(2 * s))
        cx, cy, r = size[0] / 2, size[1] / 2, size[1] * 0.38
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(90, 50, 140, 255))
        d.ellipse((cx - r * 0.45, cy - r * 0.45, cx + r * 0.45, cy + r * 0.45), fill=(20, 10, 30, 255))
        d.ellipse((cx + r * 0.2, cy - r * 0.7, cx + r * 0.6, cy - r * 0.3), fill=(255, 255, 255, 230))

    def closed_paint(d, size, s, im):
        d.arc((1 * s, -size[1], size[0] - 1 * s, size[1] - 2 * s), 20, 160, fill=(40, 30, 40, 255), width=int(3 * s))

    def cavity_paint(d, size, s, im):
        d.ellipse((0, 0, size[0], size[1]), fill=(120, 30, 40, 255))
        d.ellipse((size[0] * 0.25, size[1] * 0.55, size[0] * 0.75, size[1]), fill=(220, 110, 120, 255))

    def mouth_paint(d, size, s, im):
        d.line((2 * s, size[1] / 2, size[0] - 2 * s, size[1] / 2), fill=(110, 40, 50, 255), width=int(2 * s))

    def hair_back_paint(d, size, s, im):
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size[0], size[1] * 1.4), fill=255)
        gradient_fill(im, mask.filter(ImageFilter.GaussianBlur(2 * s)), HAIR_DARK, HAIR)

    def hair_front_paint(d, size, s, im):
        mask = Image.new("L", size, 0)
        m = ImageDraw.Draw(mask)
        m.ellipse((0, -size[1] * 0.6, size[0], size[1] * 0.75), fill=255)
        for i in range(7):            # strands hanging over the forehead, their tips see-through
            x = size[0] * (0.12 + 0.13 * i)
            m.polygon([(x - 10 * s, size[1] * 0.5), (x + 10 * s, size[1] * 0.5), (x, size[1])], fill=200)
        gradient_fill(im, mask, HAIR, HAIR_DARK)

    torso = part(ids, "10_torso", (-110, -190, 110, 0), picture((-110, -190, 110, 0), torso_paint))
    neck = part(ids, "14_neck", (-18, -215, 18, -180), picture((-18, -215, 18, -180), neck_paint))
    arm = part(ids, "16_arm_l_up", (-150, -185, -96, -20), picture((-150, -185, -96, -20), arm_paint))
    hair_back = part(ids, "20_hair_back", (-100, -150, 100, 30), picture((-100, -150, 100, 30), hair_back_paint))
    face = part(ids, "24_face_base", (-75, -140, 75, 0), picture((-75, -140, 75, 0), face_paint))
    eye_l = part(ids, "50_eye_l", (-52, -80, -14, -52), picture((-52, -80, -14, -52), eye_paint))
    eye_r = part(ids, "51_eye_r", (14, -80, 52, -52), picture((14, -80, 52, -52), eye_paint))
    closed_l = part(ids, "52_eye_closed_l", (-52, -70, -14, -58), picture((-52, -70, -14, -58), closed_paint))
    closed_r = part(ids, "53_eye_closed_r", (14, -70, 52, -58), picture((14, -70, 52, -58), closed_paint))
    cavity = part(ids, "58_mouth_cavity", (-14, -36, 14, -20), picture((-14, -36, 14, -20), cavity_paint))
    mouth = part(ids, "60_mouth", (-16, -33, 16, -25), picture((-16, -33, 16, -25), mouth_paint))
    hair_front = part(ids, "80_hair_front", (-85, -155, 85, -70), picture((-85, -155, 85, -70), hair_front_paint))
    for p in (closed_l, closed_r, cavity):
        p["opacity"] = 1.0

    head_parts = [hair_back, face, eye_l, eye_r, closed_l, closed_r, cavity, mouth, hair_front]
    head = node(ids, "head", (0, -205), head_parts)
    body = node(ids, "body", (500, 900), [torso, neck, arm, head])
    hair_front_phys = node(ids, "phys_ParamHairFront", (0, 0), [], "SimplePhysics", param=None, model_type="Pendulum",
                           map_mode="AngleLength", gravity=9.8, length=126.0, frequency=1.0, angle_damping=0.5,
                           length_damping=0.5, output_scale=[3.0, 1.0], local_only=False)
    hair_back_phys = node(ids, "phys_ParamHairBack", (0, 0), [], "SimplePhysics", param=None, model_type="Pendulum",
                          map_mode="AngleLength", gravity=9.8, length=204.0, frequency=1.0, angle_damping=0.46,
                          length_damping=0.5, output_scale=[3.0, 1.0], local_only=False)
    anchor = node(ids, "physics_anchor_ParamAngleX_ParamAngleZ", (0, 0), [hair_front_phys, hair_back_phys])
    root = node(ids, "Root", (0, 0), [body, anchor])

    # How much each head part moves when the head turns: nearer the viewer, more (parallax).
    depth = {"20_hair_back": -0.4, "24_face_base": 0.5, "50_eye_l": 1.0, "51_eye_r": 1.0, "52_eye_closed_l": 1.0,
             "53_eye_closed_r": 1.0, "58_mouth_cavity": 0.9, "60_mouth": 0.9, "80_hair_front": 1.2}

    def shift(p, dx, dy):
        n = len(points(p))
        return np.tile([dx, dy], (n, 1))

    def turn(p, amount):        # the far side narrows: points move more the nearer they are to the turn's side
        pts = points(p)
        lean = 1.0 + 0.15 * (pts[:, 0] / 75.0) * np.sign(amount)
        return np.stack([amount * depth[p["name"]] * lean, np.zeros(len(pts))], 1)

    def tilt(p, angle):         # turn about the chin
        pts = points(p)
        c, s = math.cos(angle), math.sin(angle)
        return np.stack([pts[:, 0] * c - pts[:, 1] * s, pts[:, 0] * s + pts[:, 1] * c], 1) - pts

    def squash(p, towards_y, amount):
        pts = points(p)
        return np.stack([np.zeros(len(pts)), (towards_y - pts[:, 1]) * amount], 1)

    def lip(p, drop):           # the lower half of the mouth drops
        pts = points(p)
        return np.stack([np.zeros(len(pts)), np.where(pts[:, 1] > -29, drop, 0.0)], 1)

    def corners(p, rise):       # the ends of the mouth rise
        pts = points(p)
        return np.stack([np.zeros(len(pts)), -rise * (np.abs(pts[:, 0]) / 16.0) ** 2], 1)

    def sway(p, amount):        # hair swings more towards its tips
        pts = points(p)
        y0, y1 = pts[:, 1].min(), pts[:, 1].max()
        return np.stack([amount * (pts[:, 1] - y0) / (y1 - y0), np.zeros(len(pts))], 1)

    def breathe(p, rise):
        pts = points(p)
        return np.stack([0.01 * pts[:, 0] * rise, np.full(len(pts), -rise)], 1)

    def swing(p, angle):        # the arm swings about its shoulder
        pts = points(p)
        pivot = np.array([-123.0, -180.0])
        c, s = math.cos(angle), math.sin(angle)
        rel = pts - pivot
        return np.stack([rel[:, 0] * c - rel[:, 1] * s, rel[:, 0] * s + rel[:, 1] * c], 1) + pivot - pts

    params = [
        param(ids, "ParamAngleX", -30.0, 30.0, 0.0, [0.0, 0.5, 1.0],
              [deform(p, [turn(p, -14.0), shift(p, 0, 0), turn(p, 14.0)]) for p in head_parts]),
        param(ids, "ParamAngleY", -30.0, 30.0, 0.0, [0.0, 0.5, 1.0],
              [deform(p, [shift(p, 0, 9.0 * depth[p["name"]]), shift(p, 0, 0), shift(p, 0, -9.0 * depth[p["name"]])])
               for p in head_parts]),
        param(ids, "ParamAngleZ", -30.0, 30.0, 0.0, [0.0, 0.5, 1.0],
              [deform(p, [tilt(p, -0.35), shift(p, 0, 0), tilt(p, 0.35)]) for p in head_parts]
              + [deform(neck, [tilt(neck, -0.1), shift(neck, 0, 0), tilt(neck, 0.1)])]),
        param(ids, "ParamEyeLOpen", 0.0, 1.0, 1.0, [0.0, 1.0],
              [binding(eye_l, "opacity", [0.0, 1.0]), binding(closed_l, "opacity", [1.0, 0.0]),
               deform(eye_l, [squash(eye_l, -66.0, 0.8), shift(eye_l, 0, 0)])]),
        param(ids, "ParamEyeROpen", 0.0, 1.0, 1.0, [0.0, 1.0],
              [binding(eye_r, "opacity", [0.0, 1.0]), binding(closed_r, "opacity", [1.0, 0.0]),
               deform(eye_r, [squash(eye_r, -66.0, 0.8), shift(eye_r, 0, 0)])]),
        param(ids, "ParamMouthOpenY", 0.0, 1.0, 0.0, [0.0, 0.5, 1.0],
              [binding(cavity, "opacity", [0.0, 1.0, 1.0]),
               deform(cavity, [squash(cavity, -28.0, 0.9), squash(cavity, -28.0, 0.4), shift(cavity, 0, 0)]),
               deform(mouth, [shift(mouth, 0, 0), lip(mouth, 4.0), lip(mouth, 8.0)])]),
        param(ids, "ParamMouthForm", -1.0, 1.0, 0.0, [0.0, 0.5, 1.0],
              [deform(mouth, [corners(mouth, -3.0), shift(mouth, 0, 0), corners(mouth, 3.0)])]),
        param(ids, "ParamHairFront", -1.0, 1.0, 0.0, [0.0, 0.5, 1.0],
              [deform(hair_front, [sway(hair_front, -10.0), shift(hair_front, 0, 0), sway(hair_front, 10.0)])]),
        param(ids, "ParamHairBack", -1.0, 1.0, 0.0, [0.0, 0.5, 1.0],
              [deform(hair_back, [sway(hair_back, -14.0), shift(hair_back, 0, 0), sway(hair_back, 14.0)])]),
        param(ids, "ParamBodyAngleX", -10.0, 10.0, 0.0, [0.0, 0.5, 1.0],
              [binding(body, "transform.r.y", [-0.25, 0.0, 0.25])]),
        param(ids, "ParamBodyAngleY", -10.0, 10.0, 0.0, [0.0, 0.5, 1.0],
              [binding(body, "transform.r.x", [-0.2, 0.0, 0.2])]),
        param(ids, "ParamBodyAngleZ", -10.0, 10.0, 0.0, [0.0, 0.5, 1.0],
              [binding(body, "transform.r.z", [-0.12, 0.0, 0.12])]),
        param(ids, "ParamArmLA", -10.0, 10.0, 0.0, [0.0, 0.5, 1.0],
              [deform(arm, [swing(arm, -0.35), shift(arm, 0, 0), swing(arm, 0.35)])]),
        param(ids, "ParamBreath", 0.0, 1.0, 0.0, [0.0, 1.0],
              [deform(p, [shift(p, 0, 0), breathe(p, 4.0 if p in (torso, neck, arm) else 3.0)])
               for p in [torso, neck, arm] + head_parts]),
    ]
    by_name = {p["name"]: p for p in params}
    hair_front_phys["param"] = by_name["ParamHairFront"]["uuid"]
    hair_back_phys["param"] = by_name["ParamHairBack"]["uuid"]
    params[0]["bindings"].append(binding(anchor, "transform.t.x", [-60.0, 0.0, 60.0]))
    params[2]["bindings"].append(binding(anchor, "transform.t.x", [-40.0, 0.0, 40.0]))

    data = {"meta": {"name": "fixture", "version": "1.0-alpha", "thumbnailId": 4294967295, "preservePixels": False},
            "physics": {"pixelsPerMeter": 1000.0, "gravity": 9.8}, "nodes": root, "param": params,
            "automation": [], "animations": {}}
    rest = b"TEX_SECT" + struct.pack(">I", len(pictures))
    for im in pictures:
        out = io.BytesIO()
        im.save(out, "PNG", optimize=True)
        rest += struct.pack(">I", len(out.getvalue())) + b"\x00" + out.getvalue()
    return refine.write_puppet(data, rest)


def head_turns(frames=PHYSICS_FRAMES):
    """ParamAngleX over the physics check: a quick turn one way, a hold, a slow turn back, then stillness."""
    out = []
    for i in range(frames):
        t = i * PHYSICS_DT
        if t < 0.5:
            v = 30.0 * math.sin(math.pi * t)
        elif t < 1.5:
            v = 30.0 * math.sin(math.pi * 0.5)
        elif t < 3.0:
            v = 30.0 * math.cos(math.pi * (t - 1.5) / 1.5)
        else:
            v = -30.0
        out.append(round(v, 4))
    return out


def expected(inp_bytes, lite_bytes):
    puppet = live2d_export.Puppet(inp_bytes)
    lite = lite_export.LitePuppet(lite_bytes)
    poses = []
    for name, values in POSES:
        full = dict(puppet.defaults(), **values)
        poses.append({"name": name, "set": values,
                      "parts": {p.name: {"points": [round(float(v), 4) for v in puppet.world(p, full).ravel()],
                                         "opacity": round(float(puppet.opacity(p, full)), 6)} for p in puppet.parts}})
    physics = lite_export.Physics(lite)
    turns = head_turns()
    outputs = []
    for value in turns:
        values = dict(lite.defaults(), ParamAngleX=value)
        result = physics.step(values, PHYSICS_DT)
        outputs.append({k: round(v, 6) for k, v in sorted(result.items())})
    return {"note": "Made by studio/lite_fixture.py in the main project; do not edit.", "poses": poses,
            "physics": {"dt": PHYSICS_DT, "ParamAngleX": turns, "outputs": outputs}}


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    out_dir = argv[1]
    os.makedirs(out_dir, exist_ok=True)
    inp = build()
    exact, _ = lite_export.export(inp, name="fixture", exact=True)
    small, report = lite_export.export(inp, name="fixture")
    files = {"fixture.inp": inp, "fixture.lpup": exact, "fixture-small.lpup": small,
             "expected.json": json.dumps(expected(inp, exact), separators=(",", ":")).encode()}
    for name, data in files.items():
        with open(os.path.join(out_dir, name), "wb") as f:
            f.write(data)
    print(json.dumps({"files": {k: len(v) for k, v in files.items()}, "small": report}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
