#!/usr/bin/env python3
"""Draw Lite's test character with this stage in each of its test poses: the pictures Lite's renderer must match.

    lite_frames.py STAGE_BINARY OUT_DIR [--gl es|desktop|auto]

Reads studio/fixtures/lite/fixture.inp and the poses in its expected.json, draws each pose still (no idle
movement; the hair's pendulums hang still, as no pose moves the head for long) at a fixed size and view,
and writes
OUT_DIR/frames/NN.png and OUT_DIR/frames.json (the size, view and background, and each picture's pose).
studio/fixtures/lite/ keeps the result, and Lite's tests compare their own drawings with it.

Needs Xvfb and Pillow.
"""
import json
import os
import subprocess
import sys
import tempfile

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "..", "..", "studio", "fixtures", "lite")
SIZE = (240, 320)
BACKGROUND = "202028"
WARM_UP = 1.0
HOLD = 0.6


def view_of(bounds, size, margin=0.04):
    """The puppet's rest bounds, grown a little and to the picture's shape."""
    x0, y0, x1, y1 = bounds
    w, h = x1 - x0, y1 - y0
    x0, y0, x1, y1 = x0 - margin * w, y0 - margin * h, x1 + margin * w, y1 + margin * h
    want = size[0] / size[1]
    w, h = x1 - x0, y1 - y0
    if w / h < want:
        grow = (h * want - w) / 2
        return [x0 - grow, y0, x1 + grow, y1]
    grow = (w / want - h) / 2
    return [x0, y0 - grow, x1, y1 + grow]


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2
    binary, out_dir = argv[1], argv[2]
    gl = argv[argv.index("--gl") + 1] if "--gl" in argv else "auto"
    with open(os.path.join(FIXTURE, "expected.json"), encoding="utf-8") as f:
        poses = [(p["name"], p["set"]) for p in json.load(f)["poses"]]
    sys.path.insert(0, os.path.join(HERE, "..", "..", "studio"))
    import lite_export
    with open(os.path.join(FIXTURE, "fixture.lpup"), "rb") as f:
        index = lite_export.read(f.read())[0]
    view = view_of(index["bounds"], SIZE)
    # An Inochi2D puppet's physics always runs here, and sets the settings its pendulums drive (the hair):
    # a pose that sets them shows them where the pendulums hold them instead.
    by_physics = sorted({index["params"][p["param"]]["name"] for p in index["pendulums"]})

    lines, captures, t = [{"at": 0.1, "state": "idle"}], [], WARM_UP
    for _, values in poses:
        lines.append({"at": round(t, 2), "clear": True, "ease": 0})
        if values:
            lines.append({"at": round(t + 0.01, 2), "set": values, "ease": 0})
        t += HOLD
        captures.append(round(t - 0.1, 2))
    frames = os.path.join(out_dir, "frames")
    os.makedirs(frames, exist_ok=True)
    for name in os.listdir(frames):
        os.remove(os.path.join(frames, name))
    script = tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False)
    script.write("\n".join(json.dumps(line) for line in lines) + "\n")
    script.close()
    xvfb = subprocess.Popen(["Xvfb", "-displayfd", "1", "-screen", "0", "800x1000x24"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    env = dict(os.environ, DISPLAY=":" + xvfb.stdout.readline().strip(), LIBGL_ALWAYS_SOFTWARE="1")
    env.pop("WAYLAND_DISPLAY", None)
    try:
        cmd = [binary, os.path.join(FIXTURE, "fixture.inp"), "--size", "%dx%d" % SIZE, "--gl", gl, "--still",
               "--no-stdin", "--background", BACKGROUND,
               "--view", ",".join("%.3f" % v for v in view), "--script", script.name, "--fixed-dt", "0.02",
               "--capture-dir", frames, "--capture-at", ",".join("%.2f" % c for c in captures),
               "--exit-after", "%.2f" % (captures[-1] + 0.1)]
        run = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600)
    finally:
        xvfb.terminate()
        os.unlink(script.name)
    errors = [l for l in run.stdout.splitlines() if '"error"' in l or '"fatal"' in l]
    if run.returncode != 0 or errors:
        raise SystemExit("the stage failed: %s %s" % (errors[:3], run.stderr[-400:]))
    names = []
    for i, (name, _) in enumerate(poses):
        path = os.path.join(frames, "frame_%03d.png" % i)
        target = os.path.join(frames, "%02d.png" % i)
        Image.open(path).convert("RGB").save(target, optimize=True)
        os.remove(path)
        names.append({"pose": name, "file": "frames/%02d.png" % i})
    info = {"note": "Drawn by the Standard stage with stage/tools/lite_frames.py; do not edit.",
            "size": list(SIZE), "view": view, "background": BACKGROUND, "margin": 0.94, "by_physics": by_physics,
            "frames": names}
    with open(os.path.join(out_dir, "frames.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, indent=1)
    print(json.dumps({"frames": len(names), "out": out_dir}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
