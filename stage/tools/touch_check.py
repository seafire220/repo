#!/usr/bin/env python3
"""Touch a character on the real stage with pretend fingers, and check what it does (the touch edition).

    python3 stage/tools/touch_check.py MODEL OUT.json [--size 720x1280] [--name NAME] [--stage-option OPTION ...]

MODEL is what the stage plays: a Live2D-format model (.model3.json), an Inochi2D puppet (.inp) or a VRM
avatar (.vrm). The stage runs under Xvfb, touch is turned on, and then, as a finger would:

  - where the stage says the head, face and body are is checked against the frame it draws: most of the
    face's box and much of the head's must be the character, not the background;
  - a tap on the head, a poke on the face, a stroke over the head, a poke on the body, a tap beside the
    character, a double tap, a long press, a pinch and a two-finger swipe; each must bring the event the
    core listens for and (on the character) a reaction it played;
  - the shot "bust" must bring the head closer (its box grows) and "full" put it back;
  - a dimmed screen must light up at a touch, and that touch do nothing else.

Writes OUT.json (each check, the zones, the events) and prints one line: the checks passed of all. Exits
1 if any failed. Needs Xvfb and a release build of the stage. Used for the touch edition's test of the
test characters (docs/39-touch-edition.md); only numbers are kept, no pictures.
"""
import argparse
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
STAGE = os.path.join(HERE, "..", "target", "release", "stage")
BACKGROUND = (0x10, 0x10, 0x14)


class Stage:
    """The stage, with commands in on standard input and events out on standard output."""

    def __init__(self, model, size, env, capture_dir, options=()):
        cmd = [STAGE, model, "--size", "%dx%d" % size, "--gl", "es", "--background", "101014",
               "--capture-dir", capture_dir, "--capture-at", "2.5"] + list(options)
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env=env, text=True, bufsize=1)
        self.events = queue.Queue()
        self.log = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            line = line.strip()
            if line.startswith("{"):
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                self.log.append(event)
                self.events.put(event)

    def send(self, command):
        self.proc.stdin.write(json.dumps(command) + "\n")
        self.proc.stdin.flush()

    def wait_for(self, kind, timeout=20.0, where=lambda e: True):
        """The next event of a kind (and matching `where`), or None."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                event = self.events.get(timeout=max(0.01, end - time.time()))
            except queue.Empty:
                break
            if event.get("event") == kind and where(event):
                return event
        return None

    def collect(self, seconds):
        """Every event for a while."""
        out, end = [], time.time() + seconds
        while time.time() < end:
            try:
                out.append(self.events.get(timeout=max(0.01, end - time.time())))
            except queue.Empty:
                break
        return out

    def regions(self, settle=1.3):
        """Where the touch zones are now: from the newest heartbeat after a moment (older ones in the queue
        are from before the last change)."""
        beats = [e for e in self.collect(settle) if e.get("event") == "heartbeat" and e.get("touch")]
        return beats[-1]["touch"]["regions"] if beats else None

    def finger(self, steps, gap=0.03, finger=1):
        """A finger's path: [(phase, x, y), ...], one sample every `gap` seconds."""
        for phase, x, y in steps:
            self.send({"touch_sim": {"phase": phase, "x": round(x, 4), "y": round(y, 4), "id": finger}})
            time.sleep(gap)

    def tap(self, x, y):
        self.finger([("down", x, y), ("up", x, y)], gap=0.05)

    def close(self):
        try:
            self.send({"quit": True})
            self.proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


def inside(r, x, y):
    return r[0] <= x <= r[2] and r[1] <= y <= r[3]


def coverage(picture, r):
    """How much of a box (screen fractions) is the character: pixels not the background's colour."""
    w, h = picture.size
    x0, y0 = max(0, int(r[0] * w)), max(0, int(r[1] * h))
    x1, y1 = min(w, int(r[2] * w)), min(h, int(r[3] * h))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    box = picture.crop((x0, y0, x1, y1)).convert("RGB")
    pixels = list(box.get_flattened_data()) if hasattr(box, "get_flattened_data") else list(box.getdata())
    near = sum(1 for p in pixels if max(abs(p[i] - BACKGROUND[i]) for i in range(3)) <= 6)
    return 1.0 - near / len(pixels)


def run(model, size, env, options=()):
    checks, notes = {}, {}
    with tempfile.TemporaryDirectory() as cap:
        stage = Stage(model, size, env, cap, options)
        try:
            ready = stage.wait_for("ready", timeout=60)
            if not ready:
                return {"ready": False}, notes, stage.log
            notes["format"] = ready.get("format")
            stage.send({"touch_config": {"enabled": True}})
            config = stage.wait_for("touch_config")
            checks["touch turns on"] = bool(config and config.get("enabled"))
            # The zones once the character has settled (and its 3D camera has framed it).
            time.sleep(2.0)
            beats = [e for e in stage.collect(1.3) if e.get("event") == "heartbeat" and e.get("touch")]
            regions = beats[-1]["touch"]["regions"] if beats else (config or {}).get("regions")
            # The stage's touch clock moves at most a tenth of a second a frame, so on a slow machine (software
            # drawing, several stages at once) everything is waited for longer.
            fps = max(1.0, float(beats[-1].get("fps") or 30.0)) if beats else 30.0
            pace = min(5.0, max(1.0, 12.0 / fps))
            notes["fps"] = fps
            notes["regions"] = regions
            head, face, body, eyes = regions["head"], regions["face"], regions["body"], regions["eyes"]

            def on_screen(r):
                return r[0] >= -0.05 and r[1] >= -0.05 and r[2] <= 1.05 and r[3] <= 1.05 and r[2] > r[0] and r[3] > r[1]
            checks["zones on the screen"] = all(on_screen(r) for r in (head, face, body))
            checks["face inside the head"] = \
                face[0] >= head[0] - 0.01 and face[2] <= head[2] + 0.01 and face[1] >= head[1] - 0.01
            checks["head above the body"] = (head[1] + head[3]) / 2 < (body[1] + body[3]) / 2
            checks["eyes in the face"] = inside(face, *eyes)
            frame = os.path.join(cap, "frame_000.png")
            for _ in range(50):
                if os.path.exists(frame):
                    break
                time.sleep(0.1)
            if os.path.exists(frame):
                picture = Image.open(frame)
                notes["face_coverage"] = round(coverage(picture, face), 3)
                notes["head_coverage"] = round(coverage(picture, head), 3)
                notes["body_coverage"] = round(coverage(picture, body), 3)
                checks["the face's box is on the character"] = notes["face_coverage"] >= 0.6
                checks["the head's box is on the character"] = notes["head_coverage"] >= 0.4
            else:
                checks["a frame was drawn"] = False

            # Points to touch: the head above the face, the face's middle, the body's middle, beside.
            hx = (head[0] + head[2]) / 2
            head_pt = (hx, head[1] + 0.5 * max(face[1] - head[1], 0.02))
            face_pt = ((face[0] + face[2]) / 2, (face[1] + face[3]) / 2)
            body_pt = ((body[0] + body[2]) / 2, body[1] + 0.3 * (body[3] - body[1]))
            # Beside the character: the point furthest from every zone, away from the edges' strips.

            def gap(x, y):
                if any(inside(r, x, y) for r in (head, face, body)):
                    return -1.0
                return min(max(r[0] - x, x - r[2], r[1] - y, y - r[3]) for r in (head, face, body))
            candidates = [(0.1 + 0.05 * i, 0.12 + 0.05 * j) for i in range(17) for j in range(15)]
            beside = max(candidates, key=lambda p: gap(*p))
            if gap(*beside) < 0.02:
                beside = None

            def touched(kind, zone, reaction):
                events = stage.collect(2.2 * pace)
                touch = [e for e in events if e.get("event") == "touch"]
                played = [e.get("name") for e in events if e.get("event") == "gesture" and e.get("cause") == "touch"]
                ok = any(e.get("kind") == kind and e.get("zone") == zone for e in touch)
                if reaction:
                    ok = ok and reaction in played
                return ok, {"touch": touch, "played": played}

            stage.tap(*head_pt)
            checks["a tap on the head is a pat"], notes["head_tap"] = touched("tap", "head", "headpat")
            stage.tap(*face_pt)
            checks["a poke on the face"], notes["face_poke"] = touched("poke", "face", "poke_surprised")
            w = max(0.04, (head[2] - head[0]) * 0.25)
            path = [("down", head_pt[0], head_pt[1])]
            for i in range(10):
                path.append(("move", head_pt[0] + (w if i % 2 == 0 else -w) * 0.5, head_pt[1]))
            path.append(("up", head_pt[0], head_pt[1]))
            stage.finger(path, gap=0.06)
            checks["a stroke over the head is a pat"], notes["head_stroke"] = touched("pet", "head", "headpat")
            stage.tap(*body_pt)
            checks["a poke on the body"], notes["body_poke"] = touched("poke", "body", None)
            if beside:
                stage.tap(*beside)
                checks["a tap beside the character"], notes["beside"] = touched("tap", "background", None)
            stage.tap(*face_pt)
            time.sleep(0.12)
            stage.tap(face_pt[0] + 0.005, face_pt[1])
            checks["a double tap giggles"], notes["double_tap"] = touched("double_tap", "face", "poke_giggle")
            stage.finger([("down", *body_pt)])
            time.sleep(max(0.9, 7.0 / fps))
            stage.finger([("up", *body_pt)])
            checks["a long press"], notes["long_press"] = touched("long_press", "body", None)

            # Two fingers: apart (a pinch out), then together sideways.
            cx, cy = (body[0] + body[2]) / 2, body[1] + 0.2 * (body[3] - body[1])
            stage.finger([("down", cx - 0.05, cy)], finger=1)
            stage.finger([("down", cx + 0.05, cy)], finger=2)
            stage.finger([("move", cx + 0.1, cy), ("move", cx + 0.17, cy), ("up", cx + 0.17, cy)], finger=2)
            stage.finger([("up", cx - 0.05, cy)], finger=1)
            pinch = stage.wait_for("touch_pinch", timeout=2 * pace)
            checks["a pinch"] = bool(pinch and pinch.get("dir") == "out")
            stage.finger([("down", cx + 0.1, cy - 0.03)], finger=3)
            stage.finger([("down", cx + 0.12, cy + 0.03)], finger=4)
            for step in range(1, 5):
                stage.finger([("move", cx + 0.1 - 0.05 * step, cy - 0.03)], finger=3, gap=0.01)
                stage.finger([("move", cx + 0.12 - 0.05 * step, cy + 0.03)], finger=4, gap=0.01)
            stage.finger([("up", cx - 0.1, cy - 0.03)], finger=3)
            stage.finger([("up", cx - 0.08, cy + 0.03)], finger=4)
            swipe = stage.wait_for("touch_swipe2", timeout=2 * pace)
            checks["a two-finger swipe"] = bool(swipe and swipe.get("dir") == "left")
            stage.collect(1.5 * pace)

            # Nearer, and back.
            stage.send({"shot": "bust"})
            shot = stage.wait_for("shot", timeout=5)
            time.sleep(1.0 * pace)
            near = (stage.regions(1.3 * pace) or {"head": head})["head"]
            notes["bust_head"] = near
            grow = (near[3] - near[1]) / max(1e-6, head[3] - head[1])
            notes["bust_growth"] = round(grow, 2)
            # A character drawn close already (its head nearly as wide as the screen) has nowhere nearer to go.
            close_already = head[2] - head[0] >= 0.45
            notes["close_already"] = close_already
            closer = grow > 1.15 or (close_already and grow > 0.97)
            checks["the bust shot brings the head closer"] = bool(shot) and closer
            stage.send({"shot": "full"})
            time.sleep(2.0 * pace)

            # A dimmed screen lights at a touch, and that touch does nothing else.
            stage.send({"screen": "dim"})
            stage.wait_for("screen", timeout=5, where=lambda e: e.get("screen") == "dim")
            time.sleep(0.5 * pace)
            stage.tap(*face_pt)
            events = stage.collect(1.5 * pace)
            woke = any(e.get("event") == "touch_wake" for e in events)
            lit = any(e.get("event") == "screen" and e.get("screen") == "on" for e in events)
            poked = any(e.get("event") == "touch" for e in events)
            checks["a touch lights a dimmed screen, and only that"] = woke and lit and not poked
            notes["wake"] = [e for e in events if e.get("event") in ("touch_wake", "screen", "touch", "gesture")]
            errors = [e for e in stage.log if e.get("event") in ("error", "fatal")]
            checks["no errors"] = not errors
            notes["errors"] = errors
        finally:
            stage.close()
    return checks, notes, stage.log


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("model")
    parser.add_argument("out")
    parser.add_argument("--size", default="720x1280")
    parser.add_argument("--name", default=None)
    parser.add_argument("--stage-option", action="append", default=[],
                        help="passed on to the stage (e.g. --stage-option=--vrm-animation --stage-option=full)")
    args = parser.parse_args()
    size = tuple(int(v) for v in args.size.lower().split("x"))
    xvfb = subprocess.Popen(["Xvfb", "-displayfd", "1", "-screen", "0", "%dx%dx24" % (max(size) + 64, max(size) + 64)],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        env = dict(os.environ, DISPLAY=":" + xvfb.stdout.readline().strip(), LIBGL_ALWAYS_SOFTWARE="1")
        checks, notes, log = run(args.model, size, env, args.stage_option)
    finally:
        xvfb.terminate()
    name = args.name or os.path.basename(args.model)
    passed = sum(1 for v in checks.values() if v)
    with open(args.out, "w") as f:
        json.dump({"name": name, "model": os.path.basename(args.model), "size": args.size, "checks": checks,
                   "passed": passed, "of": len(checks), "notes": notes,
                   "gestures": [e for e in log if e.get("event") == "gesture"]}, f, indent=1)
    failed = [k for k, v in checks.items() if not v]
    told = (" (failed: %s)" % "; ".join(failed)) if failed else ""
    print("%s %s: %d of %d%s" % (name, args.size, passed, len(checks), told))
    sys.exit(0 if not failed and checks else 1)


if __name__ == "__main__":
    main()
