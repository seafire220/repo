"""The touch edition (docs/39-touch-edition.md): a device with a touch screen.

The same software runs every device. Whether touch is on is the owner's choice on the settings page (Touch
on), kept with the device's own data, which updates never touch; until the owner chooses, it is as the card
was made (`--touch`, or COMPANION_TOUCH=on in /etc/default/companion, which the touch images set). So a touch
device whose card lost the setting, or a device without a touch screen that gained it by mistake, is put
right on the settings page, which every device shows, and which says when a touch screen is connected but
touch is off, or touch is on but no touch screen was found. A device with touch off never draws a control
or reacts to a finger.

The stage finds the fingers and the character's head, face and body (stage/src/touch.rs). Here:

  - the controls drawn on the screen and what each does (ui.py);
  - what the character does when touched, besides the movement the stage plays: a short spoken reaction
    now and then (if the owner wants it, never over a conversation, and not too often), counted touches
    and how close the two have grown ("bond"), treats;
  - pinching (closer or further) and swiping two fingers (another character);
  - short sounds for the controls and touches (sounds.py).
"""
import asyncio
import datetime
import json
import logging
import os
import struct
import time

log = logging.getLogger("companion.touch")

# What the character is told when touched, to answer in a sentence (kept in its memory as a turn where only
# it spoke, as speaking first is). Pats and pokes on the head, face and body.
TOUCH_PROMPTS = {
    ("pet", "head"): "(The person just gently patted your head on the screen. React naturally, in character, "
                     "in one brief, warm sentence, with a matching feeling tag.)",
    ("tap", "head"): "(The person gave your head a light pat on the screen. React briefly and naturally, in "
                     "character, in one short sentence, with a matching feeling tag.)",
    ("pet", "face"): "(The person gently stroked your cheek on the screen. React naturally, in character, in "
                     "one brief, warm or playful sentence, with a matching feeling tag.)",
    ("poke", "face"): "(The person playfully poked your cheek on the screen. React briefly, in character, in "
                      "one short, playful sentence, with a matching feeling tag.)",
    ("poke", "body"): "(The person tapped you on the screen to get your attention. React briefly, in "
                      "character, in one short sentence, with a matching feeling tag.)",
    ("double_tap", "head"): "(The person playfully tapped your head twice on the screen. React briefly and "
                            "cheerfully, in character, in one short sentence, with a matching feeling tag.)",
    ("double_tap", "face"): "(The person playfully tapped your cheek twice on the screen. React briefly, in "
                            "character, in one short sentence, with a matching feeling tag.)",
    ("double_tap", "body"): "(The person tapped you twice on the screen. React briefly, in character, in one "
                            "short sentence, with a matching feeling tag.)",
}

# Treats from the "Moods & care" sheet: what the character is told, the effect, its gesture, and the hint.
TREATS = {
    "tea": ("(The person just handed you a warm cup of tea on the screen. Thank them warmly, in character, in "
            "one brief sentence, with a matching feeling tag.)", "hearts", "nod", "Shared a warm tea"),
    "snack": ("(The person just gave you a little snack on the screen. React cheerfully, in character, in one "
              "brief sentence, with a matching feeling tag.)", "celebrate", "nod", "Gave a snack"),
    "star": ("(The person just gave you a shining gold star on the screen. React happily, in character, in one "
             "brief sentence, with a matching feeling tag.)", "celebrate", "bounce", "Gave a gold star"),
    "high_five": ("(The person just gave you a high five on the screen! React playfully, in character, in one "
                  "brief sentence, with a matching feeling tag.)", "celebrate", "wave", "High five!"),
}

COUNTS = ("headpats", "cheek_rubs", "pokes", "treats", "high_fives")
SHOTS = ("bust", "upper", "full")         # nearest first
SHOT_NAMES = {"bust": "Close up", "upper": "Upper body", "full": "Whole character"}
QUIET_AFTER_TALK = 4.0                    # seconds after a reply before a touch may be answered aloud
FAILED_QUIET = 600.0                      # seconds without spoken reactions after one failed (no network)


def edition_from_environment():
    """Whether this device's card was made as a touch edition: COMPANION_TOUCH=on (the touch images set it)."""
    return os.environ.get("COMPANION_TOUCH", "").strip().lower() in ("1", "on", "yes", "true")


def wanted(settings, edition):
    """Whether touch is on: the owner's choice (settings' touch.enabled) once made, else as the card was made."""
    enabled = (settings.get("touch") or {}).get("enabled")
    return enabled if isinstance(enabled, bool) else bool(edition)


INPUT = os.environ.get("COMPANION_INPUT_SYSFS", "/sys/class/input")
UDEV_DATA = os.environ.get("COMPANION_UDEV_DATA", "/run/udev/data")
INPUT_PROP_DIRECT = 0x02                  # the input device is the screen itself (where it is touched is a place on it)
ABS_X, ABS_MT_POSITION_X, BTN_TOUCH = 0x00, 0x35, 0x14a
_found = (0.0, None)


def touch_screen_found(now=None):
    """Whether a touch screen is connected: an input device udev calls one (ID_INPUT_TOUCHSCREEN), or, where udev
    keeps no record of it, one that is the screen itself and reports where on it a finger is. None when this
    cannot be told (no input devices to look at: not a device). Looked at again after half a minute at most."""
    global _found
    now = time.time() if now is None else now
    if now - _found[0] < 30.0:
        return _found[1]
    try:
        names = sorted(n for n in os.listdir(INPUT) if n.startswith("event"))
    except OSError:
        names = None
    found = None if names is None else any(_is_touch_screen(os.path.join(INPUT, n)) for n in names)
    _found = (now, found)
    return found


def _is_touch_screen(event):
    try:
        with open(os.path.join(event, "dev")) as f:
            major, minor = f.read().strip().split(":")
        with open(os.path.join(UDEV_DATA, "c%s:%s" % (major, minor))) as f:
            return "E:ID_INPUT_TOUCHSCREEN=1" in f.read().splitlines()      # udev's own answer
    except (OSError, ValueError):
        pass
    device = os.path.join(event, "device")
    try:
        with open(os.path.join(device, "properties")) as f:
            direct = _bits(f.read()) & INPUT_PROP_DIRECT
        with open(os.path.join(device, "capabilities", "abs")) as f:
            absolute = _bits(f.read())
        with open(os.path.join(device, "capabilities", "key")) as f:
            keys = _bits(f.read())
    except (OSError, ValueError):
        return False
    many = absolute >> ABS_MT_POSITION_X & 1
    one = absolute >> ABS_X & 1 and keys >> BTN_TOUCH & 1
    return bool(direct and (many or one))


def _bits(text):
    """An input device's bitmap from sysfs: words in hex, the highest first, each as wide as a C long."""
    width = struct.calcsize("l") * 2
    words = text.split()
    return int("".join(word.zfill(width) for word in words) or "0", 16)


class Touch:
    """The touch part of the device: given the device (device.py), which calls in here. Made on a touch
    edition, or once the owner turns touch on (`edition` says which the card was)."""

    def __init__(self, device, edition=True):
        # The controls and the sounds are loaded here, so a device without touch (which never makes a Touch)
        # never loads them.
        from .ui import TouchUI
        self.device = device
        self.edition = bool(edition)
        self.ready = False                # the stage said touch is on
        self.last_speech = 0.0            # when the character last answered a touch aloud
        self.sounds_played = []           # the latest sounds asked for (the settings page and tests)
        self.ui = TouchUI(self)

    # ----- settings
    def options(self):
        return self.device.store.settings().get("touch") or {}

    def on(self):
        """Touch is on: as the owner chose, or, until they choose, as the card was made."""
        return wanted(self.device.store.settings(), self.edition)

    def send_config(self):
        opts = self.options()
        rotation = opts.get("rotation", 0)
        self.device.stage.send({"touch_config": {
            "enabled": self.on(),
            "character_touch": bool(opts.get("character_touch", True)),
            "effects": bool(opts.get("effects", True)),
            "rotation": rotation if rotation in (0, 90, 180, 270) else 0,
        }})

    # ----- from the device
    def stage_event(self, event):
        """Every event from the stage comes here too."""
        kind = event.get("event")
        if kind == "ready":
            # A stage that started (again): touch on, the saved closeness, and the controls drawn afresh.
            self.ready = True
            self.send_config()
            self._send_shot()
            self.ui.on_stage_ready()
        elif kind == "size":
            self.ui.on_screen_resized()
        elif kind == "ui_touch":
            self.ui.handle_ui_event(event)
        elif kind == "touch":
            self.on_touch(event)
        elif kind == "touch_wake":
            # The stage lit the screen itself; the device follows (the backlight, the night screen's timer).
            self.device.activity()
            self.sound("open")
            self.device.emit("touch", {"action": "wake"})
        elif kind == "touch_pinch":
            self.change_shot(str(event.get("dir") or "out"))
        elif kind == "touch_swipe2":
            self.next_character(str(event.get("dir") or "left"))

    def state_changed(self):
        """Talking, listening, the microphone or the timers changed: the controls show it."""
        if self.ready:
            self.ui.on_state_changed()

    def screen_changed(self, mode):
        """The screen dimmed or went dark (open sheets close; the pill waits under the veil), or lit up."""
        if not self.ready or not self.on():
            return
        if mode != "on":
            self.ui.dismiss()
        else:
            self.ui.render()

    def settings_changed(self, old, new):
        if old.get("touch") != new.get("touch") and self.ready:
            self.send_config()
            if self.on():
                self.ui.render()
            else:
                self.ui.hide_all()
        elif self.ready and self.on():
            self.ui.on_state_changed()

    def setup_card(self, showing):
        """The device shows (or stops showing) its first-time setup card: the pill offers Wi-Fi."""
        self.ui.set_setup_mode(showing)

    def status(self):
        cid = self.device.active_id()
        return {
            "edition": self.edition,
            "on": self.on(),
            "ready": self.ready,
            "view": self.ui.view,
            "shot": self.shot(cid) if cid else None,
            "bond": self.stats(cid) if cid else None,
        }

    # ----- touches on the character
    def on_touch(self, event):
        """A pat, a stroke, a poke, a double tap or a long press on the character (the stage played its
        movement already): a sound, the count, and now and then a few words."""
        self.device.activity()
        kind = str(event.get("kind") or "tap")
        zone = str(event.get("zone") or "background")
        cid = self.device.active_id()
        if kind in ("pet", "tap") and zone == "head":
            self.sound("headpat")
            self.record(cid, "headpats")
        elif kind == "pet" and zone == "face":
            self.sound("headpat")
            self.record(cid, "cheek_rubs")
        elif kind in ("poke", "double_tap") and zone != "background":
            self.sound("poke")
            self.record(cid, "pokes")
        self.device.emit("touch", {"action": kind, "zone": zone})
        opts = self.options()
        if not opts.get("character_touch", True) or not opts.get("spoken_reactions", True):
            return
        prompt = TOUCH_PROMPTS.get((kind, zone))
        if prompt and self.may_speak():
            self._spawn(self.react(prompt + self._nuance(cid, kind)))

    def may_speak(self, now=None):
        """Answering a touch aloud only now and then: not within the owner's wait since the last, nor just
        after a reply, nor over a conversation, nor with no character or the microphone's owner away."""
        now = now or time.time()
        d = self.device
        wait = float(self.options().get("reaction_cooldown", 25.0))
        if now - self.last_speech < wait or now - d.last_talk < QUIET_AFTER_TALK:
            return False
        if d.state != "idle" or d.listening or d.rings or (d.conversation is not None and d.conversation.busy):
            return False
        return bool(d.active_id())

    def _nuance(self, cid, kind):
        stats = self.stats(cid) if cid else None
        if not stats:
            return ""
        nuance = ""
        if stats["style"] == "shy" and kind in ("poke", "pet"):
            nuance = " You feel a little shy at the sudden affection."
        elif stats["style"] == "playful" and kind in ("poke", "double_tap"):
            nuance = " Tease them back a little."
        if stats["total"] >= 12 and kind == "pet":
            nuance += " You have grown fond of their headpats."
        return nuance

    async def react(self, prompt, now=None):
        """Say a few words about being touched; nothing if no language model is set up (the movement and
        the sparkles were enough)."""
        d = self.device
        if not self.may_speak(now):
            return None
        from ..providers import ProviderError
        try:
            d.conversation = d.conversation or d.make_conversation()
        except ProviderError:
            return None
        self.last_speech = now or time.time()
        reply = await d.conversation.start("", prompt=prompt)
        if reply is not None and reply.error:
            # The model could not be reached: touches go unanswered aloud for a while, rather than a sound of
            # failure at every pat.
            self.last_speech = time.time() + FAILED_QUIET
        return reply

    def _spawn(self, coroutine):
        try:
            asyncio.ensure_future(coroutine)
        except RuntimeError:
            coroutine.close()

    def give_treat(self, treat):
        """A treat from the "Moods & care" sheet: an effect, a gesture, a hint, the count, and perhaps a word
        of thanks."""
        treat = str(treat or "snack").lower()
        if treat not in TREATS:
            raise ValueError("unknown treat: %s" % treat)
        prompt, effect, gesture, hint = TREATS[treat]
        d = self.device
        d.activity()
        cid = d.active_id()
        self.sound("gift")
        regions = self.regions()
        face = regions.get("face") if regions else None
        x, y = ((face[0] + face[2]) / 2, (face[1] + face[3]) / 2) if face else (0.5, 0.36)
        d.stage.send({"touch_fx": {"kind": effect, "x": round(x, 3), "y": round(y, 3)}})
        d.stage.express("happy")
        if hasattr(d.stage, "gesture"):
            d.stage.gesture(gesture)
        if cid:
            self.record(cid, "high_fives" if treat == "high_five" else "treats")
        d.overlays.hint(hint, seconds=2.0)
        d.emit("touch", {"action": "treat", "treat": treat})
        if self.options().get("spoken_reactions", True) and self.may_speak():
            self._spawn(self.react(prompt))

    def regions(self):
        """Where the stage last said the character's head, face and body are (fractions of the screen)."""
        return ((self.device.animation or {}).get("touch") or {}).get("regions")

    # ----- closer and further, and the next character
    def shot(self, cid=None):
        cid = cid or self.device.active_id()
        if not cid:
            return "full"
        if self.device.characters.drawing(cid) == "vrm":
            return self.device.animations.settings(cid).get("shot", "upper")
        saved = (self.device.characters.device_settings(cid).get("touch") or {}).get("shot")
        return saved if saved in SHOTS else "full"

    def _send_shot(self):
        cid = self.device.active_id()
        if not cid:
            return
        saved = self.shot(cid)
        if self.device.characters.drawing(cid) == "vrm" or saved != "full":
            self.device.stage.send({"shot": saved})

    def change_shot(self, direction):
        """A pinch: apart ("out") brings the character closer, together ("in") further; it is kept for the
        character."""
        d = self.device
        d.activity()
        cid = d.active_id()
        if not cid:
            return None
        current = self.shot(cid)
        at = SHOTS.index(current) if current in SHOTS else 1
        nearer = direction == "out"
        new = SHOTS[max(0, at - 1)] if nearer else SHOTS[min(len(SHOTS) - 1, at + 1)]
        if new == current:
            self.sound("tap")
            d.overlays.hint("As close as it goes" if nearer else "All of the character shows", seconds=1.5)
            return current
        if d.characters.drawing(cid) == "vrm":
            d.animations.set_settings(cid, {"shot": new})
            d.write_stage_settings(cid)
        else:
            touch = dict(d.characters.device_settings(cid).get("touch") or {})
            touch["shot"] = new
            d.characters.set_device_settings(cid, {"touch": touch})
        d.stage.send({"shot": new})
        self.sound("open")
        d.overlays.hint(SHOT_NAMES[new], seconds=1.5)
        d.emit("touch", {"action": "pinch", "dir": direction, "shot": new})
        return new

    def next_character(self, direction):
        """Two fingers swiped sideways: the next character (left) or the one before (right)."""
        d = self.device
        d.activity()
        ids = d.characters.ids()
        if len(ids) < 2:
            self.sound("tap")
            d.overlays.hint("Only one character on this device", seconds=1.8)
            return None
        cid = d.active_id()
        at = ids.index(cid) if cid in ids else 0
        new = ids[(at + (1 if direction == "left" else -1)) % len(ids)]
        name = d.characters.manifest(new).get("name", new)
        self.sound("open")
        d.overlays.hint("Switching to %s…" % name, seconds=2.0)
        d.activate(new)
        d.emit("touch", {"action": "swipe2", "dir": direction, "character": new})
        return new

    # ----- counts and closeness
    def _stats_path(self, cid):
        return self.device.characters.file(cid, "touch-stats.json")

    def stats(self, cid=None):
        """How often the character has been patted, stroked, poked and given treats, and so how close they
        are: "New friend", "Warm", "Close", then "Best friends"."""
        cid = cid or self.device.active_id()
        counts = {k: 0 for k in COUNTS}
        counts["last"] = 0
        if not cid:
            return dict(counts, total=0, bond="New friend", style="warm")
        try:
            with open(self._stats_path(cid), encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                for k in counts:
                    if isinstance(saved.get(k), (int, float)) and not isinstance(saved.get(k), bool):
                        counts[k] = max(0, int(saved[k]))
        except (OSError, ValueError, KeyError):
            pass
        total = counts["headpats"] + counts["cheek_rubs"] + counts["treats"] * 2 + counts["high_fives"]
        bond = "Best friends" if total >= 30 else ("Close" if total >= 12 else ("Warm" if total >= 3 else "New friend"))
        return dict(counts, total=total, bond=bond, style=self._style(cid))

    def _style(self, cid):
        """Shy, playful or warm, from words in the character's personality."""
        try:
            text = str(self.device.characters.persona(cid) or "").lower()
        except (OSError, KeyError, ValueError):
            text = ""
        if any(w in text for w in ("shy", "fluster", "timid", "bashful", "tsundere", "reserved")):
            return "shy"
        if any(w in text for w in ("mischiev", "playful", "teas", "energetic", "cheerful", "bubbly")):
            return "playful"
        return "warm"

    def record(self, cid, key):
        if not cid or key not in COUNTS:
            return
        from ..store import write_atomic
        stats = self.stats(cid)
        data = {k: stats[k] for k in COUNTS}
        data[key] += 1
        data["last"] = int(time.time())
        try:
            write_atomic(self._stats_path(cid), json.dumps(data))
        except (OSError, KeyError):
            pass

    # ----- small things the controls show
    def sound(self, name, force=False):
        """A short sound, unless the owner turned them off, or the character is talking or listening."""
        d = self.device
        if not force:
            if not self.options().get("sounds", True):
                return False
            if d.state in ("speaking", "listening") or d.recording is not None or d.listening:
                return False
        from . import sounds
        self.sounds_played = (self.sounds_played + [name])[-20:]
        self._spawn(sounds.play_cue(d.speaker, name))
        return True

    def time_text(self, when=None):
        """The time as the device's clock shows it: 12 or 24 hours, as set (settings "clock")."""
        from .. import weather as weather_module
        local = when or datetime.datetime.now()
        hours = (self.device.store.settings().get("clock") or {}).get("hours", "auto")
        twelve = hours == "12" or (hours == "auto" and weather_module.guess_12_hour(self.device.timezone()))
        if twelve:
            return "%d:%02d %s" % ((local.hour + 11) % 12 + 1, local.minute, "am" if local.hour < 12 else "pm")
        return "%02d:%02d" % (local.hour, local.minute)

    def usb_address(self):
        from ..device import USB_ADDRESS
        return USB_ADDRESS
