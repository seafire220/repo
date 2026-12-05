# The touch edition

Status: 2026-11-29. Built and tested on a computer: the stage with pretend fingers on all eleven test characters
(both 2D formats) and four VRM avatars, on a tall and a wide screen (`stage/tools/touch_check.py`), and the core's
controls and reactions (`core/tests/test_touch.py`). **Not yet tried on a real touch screen** (tests T19 to T26 in
`15-hardware-test-plan.md`).

The owner asked for touch screen features, kept separate and optional, so that a cheaper device can be made without
a touch screen, on the Raspberry Pi and on a TV box alike. So there are four kinds of device, one software:

| | Without touch | With touch (the touch edition) |
|---|---|---|
| **Raspberry Pi** | `companion-VERSION.img` | `companion-VERSION-touch.img` |
| **TV box** | `companion-tvbox-VERSION-BOARD[-desk-90].img` | `companion-tvbox-VERSION-BOARD[-desk-90]-touch.img` |

Every image carries the same software (touch included). What makes a touch edition is one line in the device's own
settings file, `COMPANION_TOUCH=on` in `/etc/default/companion`, which the touch images have and the others do not.
Without it, touch starts off: no controls are drawn and a finger (if the screen happens to have touch) does
nothing. Updates are the same for both editions (one update per kind of computer), and keep the line, which
belongs to the device, not to the software.

**The maker chooses, the device's owner can change it.** The maker sets touch per card by the image written to it
(the `-touch` image or the other). After that, the device's owner (the buyer) has the last word: every device's
settings page has the **Touch screen** section with **Touch on** (*Device* tab). Until the owner uses it, touch is
as the card was made; once they do, their choice is kept with the device's own data (which updates never touch)
and wins over the line, in both directions. **Reset** (which removes everything the owner added) takes the device
back to how its card was made. So a touch
device that lost the line, or one without a touch screen that gained it by some mistake, is put right there,
at once, with no restart, and a touch owner can turn touch off for a while. The section also says how the card
was made and whether a touch screen is connected (udev's word on its input devices, or what an input device
says of itself), and warns when they disagree: *a touch screen is connected, but touch is off*, or *touch is on,
but no touch screen was found*.

The earlier touch work in Gemini's fork (`seafire220/project-with-touchscreen`) was the starting point: its touch
gestures, effects, controls and tests are adapted here, not merged, and checked against every kind of character.
Its Bluetooth (not a touch feature) and its separate night mode are left out; nothing was taken from visio-app.

## Making each one

- **On GitHub:** *Actions → Make a device image* (the Pi) or *Make a TV box image*, and tick **touch** for the touch
  edition. A Pi image of each edition can be made for the same version: the second joins the first's release, with
  one copy of the source code for both.
- **On a Linux computer:** `sudo ./device/build-image.sh RASPIOS.img.xz OUT.img --touch`, or
  `sudo ./tvbox/build-image.sh ARMBIAN.img.gz OUT.img --touch [--rotate 90]`. Check it with
  `device/check-image.sh OUT.img --touch` (or `tvbox/check-image.sh ... --touch`): it checks the line is there, and
  without `--touch` that it is not.
- **An installed device:** `sudo ./device/install.sh --touch` (or `tvbox/install.sh --touch`) makes it a touch
  edition; running the installer again without it leaves it one. To make it an ordinary one again, delete the
  `COMPANION_TOUCH=on` line from `/etc/default/companion`. (On a Pi with power-cut protection the system is
  read-only: this is for the maker. The buyer, or anyone fixing one, uses **Touch on** on the settings page,
  which wins over the line.)
- **Trying it on a computer:** `COMPANION_TOUCH=on` before `device/try-on-a-computer.sh` (35-try-on-a-computer.md);
  the mouse is a finger while its left button is down.

## What the buyer can do

### Touching the character

| Touch | Where | What the character does |
|---|---|---|
| A tap | Head (the hair, and the top of the face) | A pleased pat: smiles, eyes closing happily, a blush, leaning into it; hearts |
| Stroking back and forth, or holding a finger still | Head | A pat that lasts while the hand is there: the head leans with the strokes |
| Stroking, or holding | Face | A cheek rub: a bigger blush, leaning into the hand |
| A tap (a poke) | Face | Surprise (brows up, a little jump) and a blink, then a giggle the next time: they take turns |
| A tap | Body | A giggle, or it looks up |
| Two quick taps | Anywhere on it | A giggle |
| A long press | Body | It looks at the finger (the core is told; nothing more yet) |
| Two fingers apart / together | On the character | Closer (head and shoulders) or further (all of it); kept per character |
| Two fingers sideways | On the character | The next character, or the one before |
| Any touch on a dimmed or dark screen | Anywhere | The screen lights up; that touch does nothing else |

Its eyes follow the finger while it is on the screen, and for a moment after. Now and then (at most every 25 seconds
by default, never over a conversation or just after a reply) it says a few words about being touched, in
character: a shy character a little flustered, a playful one teasing back. This uses the AI service like any reply,
and is off with one switch. If the service cannot be reached, touches go unanswered aloud for ten minutes rather
than sounding a failure at every pat. Pats, cheek rubs, pokes and treats are counted per character, and the count
decides how close the two have grown: *New friend*, *Warm*, *Close*, then *Best friends* (shown in the settings page
and the *More & care* sheet, and told to the character when it answers a pat).

Where the head, face and body are comes from the character itself, so every character can be patted where its head
is, whatever its size or place on the screen:

- **A character made by Character Studio:** its own face part (`face_base`); the head is the face with the hair round
  it (half a face to each side, three quarters above), the body below.
- **A Live2D-format model of the owner's own:** its own *HitAreas* (Head and Body), which most models name; failing
  those, its meshes named for the face.
- **A VRM avatar:** its head bone, its eyes and the height of its head at rest, placed by the camera that draws it,
  so the zones follow it as it leans and sways, and a child's head and a grown-up's each get their own size.

### The controls on the screen

A small **pill** sits at the bottom: the time and the next timer, and the green or red dot of the microphone. While
the character listens or talks, the pill says so, and a tap stops it; while an alarm or timer rings, it says which,
and a tap answers it. It steps aside while a caption shows.

- **Tap the pill, or swipe up from the bottom edge: the dock.** Talk, mute, volume and brightness (drag the bars),
  and tiles for *Characters*, *Captions*, *Sleep* (the screen dims or goes dark now, until someone touches it or
  talks), *Timers*, *Wi-Fi* and *More & care*. A tap outside it, or a swipe down, closes it; it closes by itself
  after eight seconds untouched.
- **Swipe down from the top: timers and the clock.** Quick timers (1 to 30 minutes), each running timer with a button
  to cancel it, and the next daily wake-up.
- **Swipe in from the left: things to say.** The last few lines of the conversation, four quick prompts ("How's my
  day?", a fun fact, a 25-minute focus timer, cheer me up), *Type a message* (a keyboard; the character answers as if
  it heard it) and *Talk*.
- **Characters:** each one with its picture; a tap switches to it.
- **Wi-Fi:** the networks nearby; a tap on one asks for its password with a keyboard (letters, numbers and symbols,
  shift, a button to show what was typed), or *Enter hidden network name*. On a new device the setup screen's pill
  says *Set up Wi-Fi on screen*: no phone is needed to join Wi-Fi. (Keys for the AI services are still typed on the
  settings page, never on the device's screen.)
- **More & care:** moods to show (happy, calm, wow, shy, a wave), treats (warm tea, a snack, a gold star, a high
  five: an effect, a gesture, and perhaps a word of thanks), switches for spoken reactions, touch sounds, the wake
  word and "show what it heard", *Closer*, *Further*, *Sleep now*, and the settings page's address with a QR code to
  open it on a phone.

Every control makes a short soft sound (off with a switch), and a ripple where the finger lands. While the
character listens, thinks or talks, a soft light glows along the bottom of the screen.

The controls are laid out for a screen 720 pixels across its short side and scaled to the real one, so a 5"
Touch Display 2 standing up (720×1280), a 7" 1024×600 screen either way round, and anything from 480×800 to
1920×1080 all get the same controls, sharp; on a wide screen the sheets keep to the middle and leave the character
beside them. Each place to touch is taken from where it was drawn (a test checks it on seven screen sizes).

### Settings

Every device's settings page has a **Touch screen** section on its *Device* tab: touch on or off (with how the card
was made, whether a touch screen is connected, and a warning when they disagree: above); and, while touch is on,
the character reacting; spoken reactions and the least time between them; effects; sounds; how long the dock
stays open; and, only for a touch panel mounted turned against its screen, its turn (nearly every screen needs
nothing: the compositor turns touches with the picture).

## How it works

The **stage** (`stage/src/touch.rs`, `fx.rs`) takes fingers from the window (winit's touch events under cage on the
Pi and Weston on a TV box; the mouse on a computer) and sorts them: a touch on the core's controls (it knows where
they are, `touch_capture`), a swipe in from an edge, or a touch on the character, whose zones it works out each
frame from the character (above). A stroke or a long press that starts in an edge's strip on the character still
reaches it (on a wide screen the head is near the top). It plays the reaction (five clips in
`stage/motions/library.json`: `headpat`, `cheek_rub`, `poke_surprised`, `poke_giggle`, `touch_wake`, on the same
controls as every gesture, so they work on every kind of character), blends in the eyes following the finger and
the look of being stroked, draws the effects (formulas in one small shader, no pictures), and tells the core
(`touch`, `ui_touch`, `touch_pinch`, `touch_swipe2`, `touch_wake`). Touch is off in the stage until the core sends
`touch_config`. Pictures over the character now have layers, a slide and a darkened backdrop; those from layer 80 up
show over a dimmed screen.

The **core** (`core/companion/touch/`) draws the controls as pictures with Pillow, in the overlay folder in memory,
and handles what each touch on them does with the device's own functions (talking, the microphone, volume, the
backlight, timers, alarms, characters, Wi-Fi, typed words, the night screen). Drawing is quick enough for a TV box:
on this computer the pill takes 3 ms, the dock 24 ms (15 ms on a 1024×600 screen), the keyboard 34 ms and the
largest sheet 75 ms, about five times that on a TV box's Cortex-A55; volume and brightness drags redraw only their
bars on a kept copy of the dock.

## Hardware and cost

The touch edition costs more only where the screen is a touch screen.

| | Without touch | Touch edition |
|---|---|---|
| **Raspberry Pi** | A cheaper screen: the **Waveshare 4.3" DSI** (800×480, IPS, no touch), **A$45.40**: about **A$240** for the build | The **Raspberry Pi Touch Display 2**, 5" (720×1280, five-finger touch), A$78.79 (the 7", A$105.69): about **A$273**, the build in `05-hardware-and-bom.md` |
| **TV box** | A generic 7" IPS HDMI screen, about A$30–45 *est.*: about **A$200** | The **Waveshare 7" HDMI (C)** (1024×600, IPS, five-finger touch over USB), **A$74.60**: about **A$236** (`38-tv-box-desk-device.md`) |

Notes:

- **Pi:** the Touch Display 2 is a touch screen already, so the Pi build of `05-hardware-and-bom.md` *is* the touch
  edition's hardware. With it an ordinary image works too (touch simply stays off), so the saving is in the screen.
  The 4.3" DSI screen plugs into the same socket with its own cable, but it is smaller, wide rather than tall, and
  needs its own line in `config.txt` (Waveshare's wiki gives it) in place of the Touch Display 2's; the picture
  is turned upright for it like the desk device's. It is suggested, not yet tried (T26).
- **TV box:** the Waveshare 7" (C) sends touches over its own USB lead, which also powers it. The box has two USB
  ports, used by the ReSpeaker Lite and the button board, so the touch edition's screen needs a port: plug the button
  board in through a small USB hub, or leave it out (the pill and the dock have *Talk* and *Mute*, and the remote
  still works), or join the screen's USB and the button board through a hub. The screen's touch then also powers it
  from the box: check power at full volume with the hub (T22).
- Any screen whose touch Linux sees as a multi-touch screen works (most USB "HID" touch screens do, without drivers).

## Tests

- **Stage:** `cargo test` (touch gestures, zones, the overlay layers and the commands, 150 in all), and
  `stage/tools/touch_check.py MODEL OUT.json [--size WxH]`, which runs the real stage with pretend fingers and
  checks, for one character: that the zones it reports are on the character in the frame it draws (most of the face's
  box, much of the head's), a pat, a poke, a stroke, a poke on the body, a tap beside it, a double tap, a long press,
  a pinch, a two-finger swipe, the close-up shot, and a dimmed screen waking at a touch and doing nothing else.
- **On 2026-11-29**, every test character in both 2D formats (11 × 2) and four VRM avatars, each on a tall
  720×1280 and a wide 1024×600 screen, plus two more avatars tall: **all 19 checks passed on every one of the 54
  runs**, after three fixes the first run found (below). The face's box was 79–100% the character in every run,
  the head's 47–89% (it takes in the hair, so some background beside it is expected). The close-up brought the
  head 1.2 to 4 times nearer; on the characters already drawn close it has least room to go. Two avatars again in
  full-body animation (`--stage-option=--vrm-animation --stage-option=full`): all 19 too, every reaction played.
- **Core:** `core/tests/test_touch.py` (39): a card made without touch starts with it off; the owner's switch wins
  either way, at start and at once (no restart); a touch screen found from udev or from the input device itself;
  every control; reactions and their limits; closeness; treats; pinching for 2D and 3D; the next character; the
  night screen, alarms and captions with touch; settings; and every place to touch where it was drawn, on seven
  screen sizes.
- **The settings page:** its touch section shows on every device, warns when the switch and the screen disagree,
  and saves (checked in a browser on two stand-in devices: a card without touch with a touch screen, and a touch
  card without one).

What the first run on all the characters found, and what changed:

1. On a wide screen the character's head is inside the top edge's swipe strip, so stroking the head did nothing:
   a stroke or long press that starts in an edge strip on the character now reaches the character.
2. The head's box, made from the face, was too wide (2.6 times the face's larger side, sideways too), and on two
   characters whose head reaches the top of the picture there was nowhere to pat: the head is now the face with
   the hair round it, and the top fifth of the face counts as the head.
3. A 3D avatar's body zone could run past the bottom of a close shot: zones now stop at the screen's edges.

## Not yet

- Tried on real touch screens (T19 to T26).
- A long press on the body tells the core but does nothing more; it could open the things-to-say sheet.
- Typing the AI services' keys on the device's screen: on purpose, keys are typed on the settings page only.
- Bluetooth speakers (in Gemini's fork): not a touch feature; a separate one, if wanted.
- Pi images with power-cut protection keep the edition in the read-only system, so only a maker changes it.

## Sources (2026-11-29)

- Waveshare 4.3" DSI display, non-touch, at Core Electronics:
  [A$45.40](https://core-electronics.com.au/43inch-dsi-display-800-480-pixels-ips.html); its touch version and
  Waveshare's own page: [waveshare.com](https://www.waveshare.com/43h-800480-ips.htm).
- Waveshare 7" HDMI LCD (C) (1024×600, capacitive touch) at Core Electronics:
  [A$67.82 before GST, A$74.60 with it](https://core-electronics.com.au/waveshare-7inch-lcd-ips-1024-600.html).
- Raspberry Pi Touch Display 2: `05-hardware-and-bom.md`.
