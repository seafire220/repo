"""The touch edition (docs/39-touch-edition.md): only a touch edition draws controls or reacts to touch; the
controls (pill, dock, sheets) and what each does; the character's reactions, treats, closeness and the next
character; the night screen, alarms and captions with touch; settings; and every place to touch where it
was drawn, on tall and wide screens of any size."""
import asyncio
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from PIL import Image  # noqa: E402

from companion import package  # noqa: E402
from companion.audio import Speaker  # noqa: E402
from companion.device import Device  # noqa: E402
from companion.network import NetworkError  # noqa: E402
from companion.providers import ProviderError  # noqa: E402
from companion.touch import TOUCH_PROMPTS, edition_from_environment  # noqa: E402
from companion.touch import sounds  # noqa: E402
from companion.touch.ui import ACCENT_BG, DesignScreen  # noqa: E402
from fakes import FakeLLM, FakeStage, FakeTTS  # noqa: E402
from test_package import good_files, manifest  # noqa: E402


class FakeBacklight:
    available = True

    def __init__(self):
        self.values = []

    def set(self, level):
        self.values.append(round(level, 3))
        return True


class FakeWiFi:
    def __init__(self, fail_join=None):
        self.fail_join = fail_join
        self.joined = []
        self._connected = True

    async def connected(self):
        return self._connected

    async def address(self):
        return "192.168.1.42" if self._connected else ""

    async def networks(self):
        return [{"ssid": "HomeFiber", "signal": 88, "secure": True}, {"ssid": "Guest", "signal": 52, "secure": False}]

    async def join(self, ssid, password=""):
        if self.fail_join:
            raise NetworkError(self.fail_join)
        self.joined.append((ssid, password))

    async def start_hotspot(self, *args):
        return ("Companion-Test", "test-pass")


def spot(ui, action, payload=None):
    """The middle of a place to touch, in screen fractions."""
    for x0, y0, x1, y1, act, pl in ui.hits:
        if act == action and (payload is None or pl == payload):
            return (x0 + x1) / 2, (y0 + y1) / 2
    raise AssertionError("no %r (%r) in %r" % (action, payload, [(h[4], h[5]) for h in ui.hits]))


class TouchCase(unittest.IsolatedAsyncioTestCase):
    edition = True
    screen = (720, 1280)

    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.llm = FakeLLM("Hehe, that tickles!")
        self.stage = FakeStage()
        self.wifi = FakeWiFi()
        self.device = Device(self.dir.name, speaker=Speaker(command=None, realtime=False), stage=self.stage,
                             provider_factory=lambda which, d: {"llm": self.llm, "tts": FakeTTS()}.get(which),
                             wifi=self.wifi, touch=self.edition)
        self.device.backlight = FakeBacklight()
        self.device.characters.install(package.build(good_files(), manifest()))
        self.device.store.update_settings({"active_character": "aria"})
        self.ready()

    async def asyncTearDown(self):
        for task in asyncio.all_tasks():
            if task is not asyncio.current_task():
                task.cancel()
        self.dir.cleanup()

    def ready(self, size=None):
        w, h = size or self.screen
        self.device._stage_event({"event": "ready", "width": w, "height": h})

    def ui_event(self, phase, target, x=0.5, y=0.5, direction=None):
        event = {"event": "ui_touch", "phase": phase, "target": target, "x": x, "y": y}
        if direction:
            event["dir"] = direction
        self.device._stage_event(event)

    def tap(self, action, payload=None):
        x, y = spot(self.device.touch.ui, action, payload)
        self.ui_event("tap", "panel" if self.device.touch.ui.view != "pill" else "pill", x, y)

    def sent(self, key):
        return [c[key] for c in self.stage.commands if isinstance(c, dict) and key in c]

    def overlay(self, slot):
        """The last command for a slot."""
        found = [o for o in self.sent("overlay") if o["slot"] == slot]
        return found[-1] if found else None

    def capture(self):
        return self.sent("touch_capture")[-1]


class EditionTest(TouchCase):
    async def test_a_touch_edition_turns_touch_on_and_shows_the_pill(self):
        config = self.sent("touch_config")[-1]
        self.assertEqual(config, {"enabled": True, "character_touch": True, "effects": True, "rotation": 0})
        pill = self.overlay("touch-pill")
        self.assertEqual((pill["anchor"], pill["layer"], pill.get("slide")), ("bottom", 10, "up"))
        capture = self.capture()
        self.assertFalse(capture["modal"])
        self.assertTrue(capture["edge_swipe"])
        x0, y0, x1, y1 = capture["pill"]
        self.assertTrue(0 < x0 < x1 < 1 and 0.85 < y0 < y1 <= 1, capture)
        status = self.device.status()["touch"]
        self.assertEqual((status["edition"], status["on"], status["ready"], status["view"]), (True, True, True, "pill"))

    async def test_the_owner_can_turn_touch_off_and_on_again(self):
        old = self.device.store.settings()
        new = self.device.store.update_settings({"touch": {"enabled": False}})
        self.device.settings_changed(old, new)
        self.assertFalse(self.sent("touch_config")[-1]["enabled"])
        self.assertIsNone(self.overlay("touch-pill")["image"], "the pill goes")
        self.ui_event("tap", "pill")
        self.assertEqual(self.device.touch.ui.view, "pill", "touches are ignored while off")
        old, new = new, self.device.store.update_settings({"touch": {"enabled": True}})
        self.device.settings_changed(old, new)
        self.assertTrue(self.sent("touch_config")[-1]["enabled"])
        self.assertTrue(self.overlay("touch-pill")["image"])

    async def test_the_edition_comes_from_the_environment(self):
        saved = os.environ.get("COMPANION_TOUCH")
        try:
            for value, on in (("on", True), ("1", True), ("off", False), ("", False)):
                os.environ["COMPANION_TOUCH"] = value
                self.assertEqual(edition_from_environment(), on, value)
        finally:
            if saved is None:
                os.environ.pop("COMPANION_TOUCH", None)
            else:
                os.environ["COMPANION_TOUCH"] = saved


class NoTouchTest(TouchCase):
    edition = False

    async def test_a_device_without_a_touch_screen_never_turns_touch_on(self):
        self.assertIsNone(self.device.touch)
        self.assertEqual(self.sent("touch_config"), [])
        self.assertEqual(self.sent("touch_capture"), [])
        self.assertFalse(any(o["slot"].startswith("touch") for o in self.sent("overlay")))
        status = self.device.status()["touch"]
        self.assertEqual((status["on"], status["edition"]), (False, False), "the settings page still offers the switch")
        self.assertIn("screen", status)
        # Touch events (a stage told otherwise) change nothing.
        self.device._stage_event({"event": "touch", "kind": "pet", "zone": "head"})
        self.device._stage_event({"event": "ui_touch", "phase": "tap", "target": "pill", "x": 0.5, "y": 0.95})
        self.assertFalse(os.path.exists(self.device.characters.file("aria", "touch-stats.json")))
        # Its settings still take a touch section (one settings file for every device).
        self.device.store.update_settings({"touch": {"sounds": False}})


    async def test_the_owner_can_turn_touch_on_for_a_device_made_without_it(self):
        """A touch screen whose card lost its setting (or was made without it): put right on the settings page,
        at once, and kept with the device's own data."""
        old = self.device.store.settings()
        new = self.device.store.update_settings({"touch": {"enabled": True}})
        self.device.settings_changed(old, new)
        self.assertIsNotNone(self.device.touch)
        self.assertTrue(self.sent("touch_config")[-1]["enabled"], "the running screen program is told at once")
        self.assertTrue(self.overlay("touch-pill")["image"])
        status = self.device.status()["touch"]
        self.assertEqual((status["on"], status["edition"], status["ready"]), (True, False, True))
        old, new = new, self.device.store.update_settings({"touch": {"enabled": False}})
        self.device.settings_changed(old, new)
        self.assertFalse(self.sent("touch_config")[-1]["enabled"])
        self.assertIsNone(self.overlay("touch-pill")["image"])


class OwnersChoiceTest(unittest.IsolatedAsyncioTestCase):
    """The owner's choice is kept with the device's data and wins over how the card was made, either way."""

    async def asyncTearDown(self):
        # As TouchCase: the device's background work stopped before its folder goes.
        for task in asyncio.all_tasks():
            if task is not asyncio.current_task():
                task.cancel()
        self.dir.cleanup()

    async def device_with(self, edition, enabled):
        self.dir = tempfile.TemporaryDirectory()
        from companion.store import Store
        Store(os.path.join(self.dir.name, "config")).update_settings({"touch": {"enabled": enabled}})
        stage = FakeStage()
        device = Device(self.dir.name, speaker=Speaker(command=None, realtime=False), stage=stage,
                        provider_factory=lambda which, d: None, wifi=FakeWiFi(), touch=edition)
        device._stage_event({"event": "ready", "width": 720, "height": 1280})
        return device, [c["touch_config"] for c in stage.commands if isinstance(c, dict) and "touch_config" in c]

    async def test_a_touch_card_with_touch_turned_off_starts_with_it_off(self):
        device, configs = await self.device_with(True, False)
        self.assertFalse(device.touch.on())
        self.assertFalse(configs[-1]["enabled"])

    async def test_a_card_without_touch_with_touch_turned_on_starts_with_it_on(self):
        device, configs = await self.device_with(False, True)
        self.assertIsNotNone(device.touch)
        self.assertTrue(device.touch.on())
        self.assertTrue(configs[-1]["enabled"])


class TouchScreenFoundTest(unittest.TestCase):
    """Whether a touch screen is connected, for the settings page's warnings: udev's word, or the input device's
    own description where udev keeps none."""

    def setUp(self):
        import companion.touch as touch
        self.touch = touch
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.saved = (touch.INPUT, touch.UDEV_DATA, touch._found)
        touch.INPUT = os.path.join(self.dir.name, "input")
        touch.UDEV_DATA = os.path.join(self.dir.name, "udev")
        os.makedirs(touch.UDEV_DATA)

    def tearDown(self):
        self.touch.INPUT, self.touch.UDEV_DATA, self.touch._found = self.saved

    def event(self, n, udev=None, direct=False, absolute="0", keys="0"):
        """An input device as sysfs shows it (bitmaps as 64-bit words, the highest first)."""
        folder = os.path.join(self.touch.INPUT, "event%d" % n)
        os.makedirs(os.path.join(folder, "device", "capabilities"))
        with open(os.path.join(folder, "dev"), "w") as f:
            f.write("13:%d\n" % (64 + n))
        with open(os.path.join(folder, "device", "properties"), "w") as f:
            f.write("2\n" if direct else "0\n")
        for name, bits in (("abs", absolute), ("key", keys)):
            with open(os.path.join(folder, "device", "capabilities", name), "w") as f:
                f.write(bits + "\n")
        if udev is not None:
            with open(os.path.join(self.touch.UDEV_DATA, "c13:%d" % (64 + n)), "w") as f:
                f.write("E:ID_INPUT=1\n" + ("E:ID_INPUT_TOUCHSCREEN=1\n" if udev else "E:ID_INPUT_MOUSE=1\n"))

    def found(self):
        self.touch._found = (0.0, None)
        return self.touch.touch_screen_found(now=1000.0)

    def test_nothing_to_look_at_cannot_tell(self):
        self.assertIsNone(self.found())

    def test_udevs_word_counts_first(self):
        self.event(0, udev=False, direct=True, absolute="60000000000000")       # says a mouse: believed
        self.assertFalse(self.found())
        self.event(1, udev=True)
        self.assertTrue(self.found())

    def test_without_udev_a_screen_that_reports_where_it_is_touched(self):
        self.event(0, absolute="3", keys="10000 0 0 0 0 0")                    # a mouse pad: not the screen
        self.assertFalse(self.found())
        self.event(1, direct=True, absolute="60000000000000")                   # multi-touch on the screen itself
        self.assertTrue(self.found())

    def test_a_single_touch_panel_on_the_screen(self):
        # ABS_X and ABS_Y, and BTN_TOUCH (key 0x14a: bit 10 of the sixth word up).
        self.event(0, direct=True, absolute="3", keys="400 0 0 0 0 0")
        self.assertTrue(self.found())

    def test_looked_at_again_after_half_a_minute(self):
        self.assertIsNone(self.found())
        self.event(0, udev=True)
        self.assertIsNone(self.touch.touch_screen_found(now=1010.0), "kept for a while")
        self.assertTrue(self.touch.touch_screen_found(now=1031.0))


class ControlsTest(TouchCase):
    async def test_the_pill_opens_the_dock_and_a_tap_outside_closes_it(self):
        self.ui_event("tap", "pill")
        ui = self.device.touch.ui
        self.assertEqual(ui.view, "dock")
        dock = self.overlay("touch-dock")
        self.assertEqual((dock["layer"], dock["slide"], dock["scrim"]), (30, "up", 0.28))
        self.assertTrue(self.capture()["modal"])
        self.assertEqual(self.capture()["panel"], ui.panel_rect)
        self.assertIsNone(self.overlay("touch-pill")["image"])
        self.ui_event("tap", "backdrop", 0.5, 0.2)
        self.assertEqual(ui.view, "pill")
        self.assertFalse(self.capture()["modal"])
        self.assertIsNone(self.overlay("touch-dock")["image"])

    async def test_swipes_from_the_edges_open_their_sheets(self):
        ui = self.device.touch.ui
        for direction, view in (("up", "dock"), ("down", "timers"), ("right", "prompts")):
            self.ui_event("swipe", "edge", direction=direction)
            self.assertEqual(ui.view, view, direction)
            sheet = self.overlay("touch-dock" if view == "dock" else "touch-sheet")
            self.assertTrue(sheet["image"])
            self.ui_event("swipe", "panel", direction="down")
            self.assertEqual(ui.view, "pill", "a swipe down closes it")

    async def test_talk_mute_volume_and_brightness_in_the_dock(self):
        pressed = []
        self.device.button = lambda: pressed.append(True)
        self.ui_event("tap", "pill")
        self.tap("talk")
        self.assertEqual(pressed, [True])
        self.tap("mute")
        self.assertTrue(self.device.muted)
        self.assertTrue(self.overlay("mic-off")["image"], "the microphone-off sign shows")
        self.tap("mute")
        self.assertFalse(self.device.muted)
        ui = self.device.touch.ui
        x0, y0, x1, y1, _, _ = next(h for h in ui.hits if h[4] == "slider_volume")
        self.ui_event("down", "panel", x0 + (x1 - x0) * 0.25, (y0 + y1) / 2)
        self.ui_event("move", "panel", x0 + (x1 - x0) * 0.6, (y0 + y1) / 2)
        self.ui_event("up", "panel", x0 + (x1 - x0) * 0.6, (y0 + y1) / 2)
        self.assertAlmostEqual(self.device.store.settings()["volume"], 0.6, places=2)
        self.assertAlmostEqual(self.device.speaker.volume, 0.6, places=2)
        x0, y0, x1, y1, _, _ = next(h for h in ui.hits if h[4] == "slider_brightness")
        self.ui_event("down", "panel", x0 + (x1 - x0) * 0.5, (y0 + y1) / 2)
        self.ui_event("up", "panel", x0 + (x1 - x0) * 0.5, (y0 + y1) / 2)
        brightness = self.device.store.settings()["screen"]["brightness"]
        self.assertTrue(50 <= brightness <= 60, brightness)
        self.assertAlmostEqual(self.device.backlight.values[-1], brightness / 100, places=2)

    async def test_timers_set_count_down_and_cancel(self):
        self.ui_event("swipe", "edge", direction="down")
        self.tap("quick_timer", (300, "5m"))
        self.assertIn("5m timer", self.device.timers)
        self.assertEqual(self.device.touch.ui.view, "timers")
        self.tap("cancel_timer", "5m timer")
        self.assertNotIn("5m timer", self.device.timers)

    async def test_a_ringing_alarm_is_answered_with_a_tap_on_the_pill(self):
        stopped = []
        self.device.rings = {"Tea timer": asyncio.ensure_future(asyncio.sleep(3600))}
        self.device.stop_ringing = lambda why="stopped": stopped.append(why) or self.device.rings.clear() or True
        ui = self.device.touch.ui
        ui.render()
        self.assertEqual([h[4] for h in ui.hits], ["pill"])
        self.ui_event("tap", "pill")
        self.assertEqual(stopped, ["touched"])
        self.assertEqual(ui.view, "pill", "the dock does not open for the answer")

    async def test_characters_switch_from_the_sheet_and_with_two_fingers(self):
        self.device.characters.install(package.build(good_files(), manifest(id="bea", name="Bea")))
        self.ui_event("tap", "pill")
        self.tap("open_characters")
        self.tap("select_character", "bea")
        self.assertEqual(self.device.active_id(), "bea")
        self.assertIn({"quit": True}, self.stage.commands, "the stage starts again with Bea")
        self.device._stage_event({"event": "touch_swipe2", "dir": "left"})
        self.assertEqual(self.device.active_id(), "aria")
        self.device._stage_event({"event": "touch_swipe2", "dir": "right"})
        self.assertEqual(self.device.active_id(), "bea")

    async def test_joining_wi_fi_on_the_screen(self):
        ui = self.device.touch.ui
        self.ui_event("tap", "pill")
        self.tap("open_wifi")
        await asyncio.sleep(0.05)
        self.assertEqual([n["ssid"] for n in ui.wifi_networks], ["HomeFiber", "Guest"])
        self.tap("wifi_pick", ui.wifi_networks[0])
        self.assertEqual((ui.view, ui.kb_target, ui.kb_ssid), ("keyboard", "wifi_password", "HomeFiber"))
        for key in "short":
            self.tap("kb_key", key)
        self.tap("kb_key", "submit")
        self.assertIn("8 characters", ui.kb_error)
        for key in ["clear"] + list("secret") + ["mode_num", "1", "2", "mode_abc"]:
            self.tap("kb_key", key)
        self.assertEqual(ui.kb_text, "secret12")
        self.tap("kb_key", "submit")
        await asyncio.sleep(0.05)
        self.assertEqual(self.wifi.joined, [("HomeFiber", "secret12")])
        self.assertEqual(ui.view, "pill")

    async def test_typing_and_quick_prompts_talk_to_the_character(self):
        said = []

        async def say(text):
            said.append(text)
        self.device.say = say
        ui = self.device.touch.ui
        self.ui_event("swipe", "edge", direction="right")
        self.tap("send_prompt", spot_payload(ui, "send_prompt"))
        await asyncio.sleep(0)
        self.assertTrue(said and said[0].startswith("How's my day looking?"))
        self.ui_event("swipe", "edge", direction="right")
        self.tap("open_chat_kb")
        self.assertEqual((ui.view, ui.kb_target), ("keyboard", "chat_message"))
        for key in "hi":
            self.tap("kb_key", key)
        self.tap("kb_key", "submit")
        await asyncio.sleep(0)
        self.assertEqual(said[-1], "Hi", "a message starts with a capital, as a phone's keyboard does")

    async def test_the_pill_steps_aside_for_captions(self):
        self.device.overlays.caption("Hello there.")
        self.assertIsNone(self.overlay("touch-pill")["image"])
        self.assertIsNone(self.capture()["pill"])
        self.device.overlays.hide("caption")
        self.assertTrue(self.overlay("touch-pill")["image"])

    async def test_the_controls_follow_talking_listening_and_muting(self):
        ui = self.device.touch.ui
        before = len([o for o in self.sent("overlay") if o["slot"] == "touch-pill"])
        self.device.set_state("speaking")
        self.device.set_muted(True)
        after = len([o for o in self.sent("overlay") if o["slot"] == "touch-pill"])
        self.assertGreaterEqual(after - before, 2, "drawn again for each change")
        self.assertEqual(ui.view, "pill")


def spot_payload(ui, action):
    return next(h[5] for h in ui.hits if h[4] == action)


class CharacterTouchTest(TouchCase):
    async def test_a_pat_is_counted_and_answered_now_and_then(self):
        self.device._stage_event({"event": "touch", "kind": "pet", "zone": "head", "x": 0.5, "y": 0.1})
        await asyncio.sleep(0.2)
        stats = self.device.touch.stats("aria")
        self.assertEqual((stats["headpats"], stats["bond"]), (1, "New friend"))
        self.assertEqual(len(self.llm.calls), 1)
        self.assertIn("patted your head", self.llm.calls[0][1][-1]["content"])
        # Not again so soon: the owner's wait between spoken reactions.
        self.device._stage_event({"event": "touch", "kind": "poke", "zone": "face"})
        await asyncio.sleep(0.2)
        self.assertEqual(len(self.llm.calls), 1)
        self.assertEqual(self.device.touch.stats("aria")["pokes"], 1)

    async def test_never_over_a_conversation_nor_when_turned_off(self):
        touch = self.device.touch
        self.device.last_talk = time.time()
        self.assertFalse(touch.may_speak(), "just after a reply")
        self.device.last_talk = 0.0
        self.device.state = "listening"
        self.assertFalse(touch.may_speak())
        self.device.state = "idle"
        self.assertTrue(touch.may_speak())
        self.device.store.update_settings({"touch": {"spoken_reactions": False}})
        self.device._stage_event({"event": "touch", "kind": "pet", "zone": "face"})
        await asyncio.sleep(0.2)
        self.assertEqual(self.llm.calls, [], "the movement only")
        self.assertEqual(touch.stats("aria")["cheek_rubs"], 1)

    async def test_with_no_language_model_the_touch_still_counts(self):
        def nothing(which, d):
            raise ProviderError("no key for the language model")
        self.device.provider_factory = nothing
        self.device._stage_event({"event": "touch", "kind": "pet", "zone": "head"})
        await asyncio.sleep(0.1)
        self.assertEqual(self.device.touch.stats("aria")["headpats"], 1)
        self.assertIsNone(self.device.conversation)

    async def test_a_failed_reaction_keeps_touches_quiet_for_a_while(self):
        self.llm.fail = "start"
        self.device._stage_event({"event": "touch", "kind": "pet", "zone": "head"})
        await asyncio.sleep(0.3)
        self.assertEqual(len(self.llm.calls), 1)
        self.assertGreater(self.device.touch.last_speech, time.time() + 500)
        self.assertFalse(self.device.touch.may_speak(now=time.time() + 60))

    async def test_every_reaction_prompt_asks_for_one_sentence_in_character(self):
        for (kind, zone), prompt in TOUCH_PROMPTS.items():
            self.assertIn("in character", prompt, (kind, zone))
            self.assertTrue(prompt.startswith("(") and prompt.endswith(")"))

    async def test_closeness_grows_with_pats_and_treats(self):
        touch = self.device.touch
        for _ in range(3):
            touch.record("aria", "headpats")
        self.assertEqual(touch.stats("aria")["bond"], "Warm")
        for _ in range(5):
            touch.record("aria", "treats")
        self.assertEqual(touch.stats("aria")["bond"], "Close")
        with open(self.device.characters.file("aria", "touch-stats.json"), "w") as f:
            f.write("not json")
        self.assertEqual(touch.stats("aria")["total"], 0, "a damaged count starts again")

    async def test_a_treat_shows_an_effect_a_gesture_and_a_hint(self):
        self.device.touch.give_treat("tea")
        self.assertEqual(self.sent("touch_fx")[-1]["kind"], "hearts")
        self.assertIn({"express": "happy"}, self.stage.commands)
        self.assertIn({"gesture": "nod"}, self.stage.commands)
        self.assertEqual(self.device.touch.stats("aria")["treats"], 1)
        with self.assertRaises(ValueError):
            self.device.touch.give_treat("cake")

    async def test_a_touch_wakes_a_sleeping_screen_and_its_backlight(self):
        self.device.set_screen("off")
        self.assertEqual(self.device.backlight.values[-1], 0.0)
        self.device._stage_event({"event": "touch_wake", "x": 0.5, "y": 0.5})
        self.assertEqual(self.device.screen_mode, "on")
        self.assertEqual(self.device.backlight.values[-1], 1.0)

    async def test_sleep_from_the_dock_lasts_until_someone_is_there(self):
        self.ui_event("tap", "pill")
        self.tap("sleep")
        self.assertEqual(self.device.screen_mode, "off")
        self.assertEqual(self.device.screen_step(), "off", "the night screen's watch leaves it asleep")
        self.device.activity()
        self.assertEqual(self.device.screen_mode, "on")
        self.assertEqual(self.device.screen_step(), "on")

    async def test_the_screen_dimming_closes_an_open_sheet(self):
        self.ui_event("swipe", "edge", direction="down")
        self.device.set_screen("dim")
        self.assertEqual(self.device.touch.ui.view, "pill")


class ShotTest(TouchCase):
    async def test_pinching_brings_a_2d_character_closer_and_it_is_kept(self):
        touch = self.device.touch
        self.assertEqual(touch.shot("aria"), "full")
        self.device._stage_event({"event": "touch_pinch", "dir": "out"})
        self.assertEqual(self.sent("shot")[-1], "upper")
        self.device._stage_event({"event": "touch_pinch", "dir": "out"})
        self.assertEqual(self.sent("shot")[-1], "bust")
        self.assertIsNone(touch.change_shot("out") and None)
        self.assertEqual(self.sent("shot").count("bust"), 1, "as close as it goes: nothing sent")
        self.assertEqual(self.device.characters.device_settings("aria")["touch"]["shot"], "bust")
        # A stage that starts again is told.
        self.ready()
        self.assertEqual(self.sent("shot")[-1], "bust")
        self.device._stage_event({"event": "touch_pinch", "dir": "in"})
        self.assertEqual(self.sent("shot")[-1], "upper")

    async def test_a_3d_avatar_keeps_its_shot_with_its_animation_settings(self):
        self.device.characters.drawing = lambda cid: "vrm"
        written = []
        self.device.write_stage_settings = lambda cid=None: written.append(cid)
        self.assertEqual(self.device.touch.shot("aria"), "upper")
        self.device._stage_event({"event": "touch_pinch", "dir": "in"})
        self.assertEqual(self.device.animations.settings("aria")["shot"], "full")
        self.assertEqual(written, ["aria"])
        self.assertEqual(self.sent("shot")[-1], "full")


class LayoutTest(TouchCase):
    async def test_every_place_to_touch_is_where_it_was_drawn_on_any_screen(self):
        ui = self.device.touch.ui
        for size in ((720, 1280), (1280, 720), (1024, 600), (600, 1024), (480, 800), (1920, 1080), (800, 480)):
            self.device._stage_event({"event": "size", "width": size[0], "height": size[1]})
            for view in ("pill", "dock", "characters", "timers", "status", "wifi", "prompts"):
                ui.open_view(view, quiet=True)
                rect = ui.panel_rect if view != "pill" else ui.pill_rect
                self.assertTrue(rect and 0 <= rect[0] < rect[2] <= 1 and 0 <= rect[1] < rect[3] <= 1, (size, view))
                for x0, y0, x1, y1, action, _ in ui.hits:
                    self.assertTrue(rect[0] - 1e-3 <= x0 < x1 <= rect[2] + 1e-3, (size, view, action))
                    self.assertTrue(rect[1] - 1e-3 <= y0 < y1 <= rect[3] + 1e-3, (size, view, action))
                slot = {"pill": "touch-pill", "dock": "touch-dock"}.get(view, "touch-sheet")
                name = self.device.overlays.shown[slot]
                with Image.open(os.path.join(self.device.overlays.folder, name)) as img:
                    w, h = img.size
                    # A picture fits the screen as drawn (the stage would shrink it otherwise).
                    self.assertLessEqual(w, size[0] * 0.96 + 1, (size, view))
                    if view == "dock":
                        # Inside the talk button's place to touch (by its left edge, and above and below its
                        # words) is the button's colour: it is drawn where it is touched.
                        x0, y0, x1, y1, _, _ = next(h for h in ui.hits if h[4] == "talk")
                        for fx, fy in ((0.03, 0.5), (0.5, 0.12), (0.5, 0.88)):
                            x, y = x0 + (x1 - x0) * fx, y0 + (y1 - y0) * fy
                            px = img.getpixel((int((x - rect[0]) / (rect[2] - rect[0]) * w),
                                               int((y - rect[1]) / (rect[3] - rect[1]) * h)))
                            self.assertLess(sum(abs(a - b) for a, b in zip(px[:3], ACCENT_BG[:3])), 60, (size, px))

    async def test_wide_screens_get_a_sheet_that_leaves_the_character_beside_it(self):
        ui = self.device.touch.ui
        self.device._stage_event({"event": "size", "width": 1280, "height": 720})
        ui.open_view("timers", quiet=True)
        self.assertLess(ui.panel_rect[2] - ui.panel_rect[0], 0.6)
        self.assertEqual(DesignScreen((1280, 720)).unit, 1.0)
        self.assertAlmostEqual(DesignScreen((480, 800)).unit, 480 / 720)


class SettingsTest(unittest.TestCase):
    def test_touch_settings_are_checked(self):
        from companion.store import Store
        with tempfile.TemporaryDirectory() as d:
            store = Store(d)
            store.update_settings({"touch": {"sounds": False, "reaction_cooldown": 60, "rotation": 180}})
            touch = store.settings()["touch"]
            self.assertEqual((touch["sounds"], touch["reaction_cooldown"], touch["rotation"], touch.get("enabled")),
                             (False, 60, 180, None), "on or off: not chosen until the owner chooses")
            store.update_settings({"touch": {"enabled": False}})
            self.assertIs(store.settings()["touch"]["enabled"], False, "and kept once chosen")
            for bad in ({"enabled": "yes"}, {"reaction_cooldown": 2}, {"auto_hide": 90}, {"rotation": 45},
                        {"rotation": True}, {"effects": 1}):
                with self.assertRaises(ValueError, msg=bad):
                    store.update_settings({"touch": bad})


class SoundsTest(unittest.TestCase):
    def test_sounds_are_short_and_quieter_at_a_lower_volume(self):
        for name in sounds.CUES:
            pcm = sounds.pcm_for(name)
            self.assertTrue(0 < len(pcm) / 2 / sounds.RATE < 0.4, name)
        loud = sounds.pcm_for("tap")
        quiet = sounds.pcm_for("tap", 0.3)
        self.assertEqual(len(loud), len(quiet))
        peak = lambda pcm: max(abs(b) for b in memoryview(pcm).cast("h"))  # noqa: E731
        self.assertLess(peak(quiet), peak(loud))
        self.assertEqual(sounds.pcm_for("nothing"), b"")

    def test_no_player_means_no_sound(self):
        self.assertFalse(asyncio.run(sounds.play_cue(Speaker(command=None), "tap")))


if __name__ == "__main__":
    unittest.main()
