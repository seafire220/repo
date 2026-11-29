//! Touch on the screen, for the touch edition (docs/39-touch-edition.md).
//!
//! Each finger (or the mouse, on a computer) arrives as samples in screen fractions, 0 to 1 across and
//! down. This sorts them into:
//! - a touch that wakes a dimmed or dark screen (and does nothing else);
//! - touches for the core's on-screen controls: its panel or sheet, its small "pill", a tap outside an
//!   open panel, and swipes in from the screen's edges (`ui_touch` events; the core draws the controls
//!   as overlays and says where they are with `touch_capture`);
//! - touches on the character: a pat on the head, a rub of the cheek (stroking back and forth), a poke,
//!   a double tap, a long press, and the eyes following the finger;
//! - two fingers on the character: pinching (closer or further, `touch_pinch`) and swiping sideways
//!   together (another character, `touch_swipe2`).
//!
//! Where the head, face and body are comes from the character itself (`Regions`): a 2D character's own
//! parts and a Live2D-format model's own hit areas (puppet_info.rs), placed by the camera that draws them,
//! and a 3D avatar's bones, placed by its renderer. Nothing here draws or touches OpenGL, so every
//! gesture is tested below.
//!
//! Touch is off until the core turns it on (`touch_config`): devices without a touch screen never
//! react to anything here.

use serde_json::{json, Value};

use crate::behaviour::Pose;
use crate::fx::FxState;
use crate::smooth::Spring;

/// Where a finger is in its touch.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Phase {
	Down,
	Move,
	Up,
	Cancel,
}

impl Phase {
	pub fn parse(name: &str) -> Option<Self> {
		match name {
			"down" | "start" => Some(Self::Down),
			"move" => Some(Self::Move),
			"up" | "end" => Some(Self::Up),
			"cancel" => Some(Self::Cancel),
			_ => None,
		}
	}
}

/// One finger's place, in fractions of the screen: x from the left edge (0) to the right (1), y from
/// the top (0) to the bottom (1).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct TouchSample {
	pub id: u64,
	pub phase: Phase,
	pub x: f32,
	pub y: f32,
}

/// A rectangle in screen fractions: left, top, right, bottom.
pub type Rect = [f32; 4];

fn in_rect(x: f32, y: f32, r: Rect) -> bool {
	x >= r[0] && x <= r[2] && y >= r[1] && y <= r[3]
}

/// What part of the character a touch is on.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Zone {
	/// The top of the head (and the hair): somewhere to pat.
	Head,
	/// The face: cheeks to poke or rub.
	Face,
	Body,
	/// Beside the character.
	Background,
}

impl Zone {
	pub fn name(self) -> &'static str {
		match self {
			Zone::Head => "head",
			Zone::Face => "face",
			Zone::Body => "body",
			Zone::Background => "background",
		}
	}
}

/// Where the character's head, face and body are on the screen now, and its eyes.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Regions {
	pub head: Rect,
	pub face: Rect,
	pub body: Rect,
	pub eyes: (f32, f32),
}

impl Default for Regions {
	/// A character standing in the middle, seen from the waist up: until the character says otherwise.
	fn default() -> Self {
		Self { head: [0.33, 0.05, 0.67, 0.42], face: [0.38, 0.18, 0.62, 0.42], body: [0.2, 0.42, 0.8, 1.0], eyes: (0.5, 0.28) }
	}
}

impl Regions {
	/// The zone a point is in. The face is inside the head's box (the head's box takes in the hair); the top
	/// fifth of the face (the hairline) is the head's, so a character whose head reaches the top of the screen
	/// can still be patted.
	pub fn zone(&self, x: f32, y: f32) -> Zone {
		if in_rect(x, y, self.face) {
			if y < self.face[1] + 0.2 * (self.face[3] - self.face[1]) { Zone::Head } else { Zone::Face }
		} else if in_rect(x, y, self.head) {
			Zone::Head
		} else if in_rect(x, y, self.body) {
			Zone::Body
		} else {
			Zone::Background
		}
	}

	/// A 2D character's head, face and body boxes in its own units (PuppetInfo::touch_boxes), placed as
	/// its camera draws them: `scale` pixels per unit, `centre` (in its units) in the middle of a `w` by
	/// `h` screen. Both 2D renderers put a larger y lower on the screen.
	pub fn from_boxes((head, face, body): (Rect, Rect, Rect), centre: (f32, f32), scale: f32, w: f32, h: f32) -> Self {
		let place = |r: Rect| -> Rect {
			let x = |v: f32| (0.5 * w + scale * (v - centre.0)) / w.max(1.0);
			let y = |v: f32| (0.5 * h + scale * (v - centre.1)) / h.max(1.0);
			[x(r[0]), y(r[1]), x(r[2]), y(r[3])]
		};
		let face = place(face);
		Self {
			head: place(head),
			eyes: ((face[0] + face[2]) * 0.5, face[1] + 0.42 * (face[3] - face[1])),
			face,
			body: place(body),
		}
	}

	/// Kept on the screen: a box past an edge (a body below the bottom of a close shot) ends at the edge.
	pub fn clamped(self) -> Self {
		let c = |r: Rect| -> Rect { [r[0].clamp(0.0, 1.0), r[1].clamp(0.0, 1.0), r[2].clamp(0.0, 1.0), r[3].clamp(0.0, 1.0)] };
		Self { head: c(self.head), face: c(self.face), body: c(self.body), eyes: self.eyes }
	}

	pub fn json(&self) -> Value {
		let r = |r: Rect| json!([round3(r[0]), round3(r[1]), round3(r[2]), round3(r[3])]);
		json!({"head": r(self.head), "face": r(self.face), "body": r(self.body), "eyes": [round3(self.eyes.0), round3(self.eyes.1)]})
	}
}

/// The core's touch settings (`{"touch_config": ...}`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct TouchConfig {
	/// Touch does anything at all (the touch edition; off on devices without a touch screen).
	pub enabled: bool,
	/// Touching the character makes it react (off: only the on-screen controls answer).
	pub character_touch: bool,
	/// Ripples, hearts and sparkles where the screen is touched, and the listening light.
	pub effects: bool,
	/// For a touch panel mounted turned from its screen: degrees clockwise (0, 90, 180 or 270). The
	/// screen's own rotation needs nothing here (the compositor turns touches with it).
	pub rotation: u16,
}

impl Default for TouchConfig {
	fn default() -> Self {
		Self { enabled: false, character_touch: true, effects: true, rotation: 0 }
	}
}

fn rotate_point(x: f32, y: f32, deg: u16) -> (f32, f32) {
	match deg {
		90 => (1.0 - y, x),
		180 => (1.0 - x, 1.0 - y),
		270 => (y, 1.0 - x),
		_ => (x, y),
	}
}

/// Where the core's on-screen controls are now (`{"touch_capture": ...}`).
#[derive(Clone, Debug, PartialEq)]
pub struct TouchCapture {
	/// A panel or sheet is open: touches never reach the character, and a tap outside the panel
	/// closes it.
	pub modal: bool,
	/// The open panel's rectangle.
	pub panel: Option<Rect>,
	/// The small pill at the bottom, when it shows.
	pub pill: Option<Rect>,
	/// Swipes in from the edges open the controls (bottom: the dock; top: the status sheet; left:
	/// things to say).
	pub edge_swipe: bool,
}

impl Default for TouchCapture {
	fn default() -> Self {
		Self { modal: false, panel: None, pill: None, edge_swipe: true }
	}
}

/// What a touch asks of the stage.
#[derive(Clone, Debug, Default)]
pub struct TouchOutput {
	/// Events for the core.
	pub events: Vec<Value>,
	/// Reactions for the character to play (stage/motions/library.json).
	pub reactions: Vec<&'static str>,
	/// Light the screen now (it was dimmed or dark).
	pub wake_screen: bool,
	/// Wake the character if it dozes (director.rs).
	pub poke_director: bool,
	/// Blink now (a poke near the eyes).
	pub blink: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Route {
	/// Woke the screen; the rest of this touch does nothing.
	ConsumedWake,
	UiPanel,
	UiBackdrop,
	UiPill,
	EdgeBottom,
	EdgeTop,
	EdgeLeft,
	Character,
}

struct ActiveTouch {
	id: u64,
	route: Route,
	start_x: f32,
	start_y: f32,
	x: f32,
	y: f32,
	start_t: f32,
	total_dist: f32,
	/// Stroking back and forth: the last sideways direction, how often it turned, and how far the
	/// finger went over the head or face.
	last_dx_sign: i8,
	reversals: u32,
	pet_dist: f32,
	petting: bool,
	pet_zone: Zone,
	pet_event_sent: bool,
	last_pet_fx: f32,
	last_pet_reaction: f32,
	long_press_fired: bool,
	last_ui_move: f32,
	edge_swiped: bool,
}

/// Two fingers on the character.
struct MultiTouch {
	id1: u64,
	id2: u64,
	start1: (f32, f32),
	start2: (f32, f32),
	pos1: (f32, f32),
	pos2: (f32, f32),
	start_dist: f32,
	fired: bool,
}

const TAP_MAX_DIST: f32 = 0.045;
const TAP_MAX_TIME: f32 = 0.45;
const DOUBLE_TAP_GAP: f32 = 0.34;
const DOUBLE_TAP_DIST: f32 = 0.085;
const LONG_PRESS_TIME: f32 = 0.55;
const SWIPE_MIN_DIST: f32 = 0.085;
const EDGE_SWIPE_MIN: f32 = 0.065;
const PINCH_MIN_DELTA: f32 = 0.11;
const SWIPE2_MIN_DIST: f32 = 0.13;
/// Seconds the eyes stay on where the finger was after it lifts.
const LOOK_LINGER: f32 = 1.2;
/// A dragged slider is told about at most this often (seconds).
const UI_MOVE_INTERVAL: f32 = 0.03;
/// How often a long stroke plays its reaction again (seconds).
const PET_REACTION_EVERY: f32 = 1.45;
/// Edges: the bottom and top strips and the left strip that start swipes.
const EDGE_BOTTOM: f32 = 0.88;
const EDGE_TOP: f32 = 0.09;
const EDGE_LEFT: f32 = 0.06;

pub struct TouchEngine {
	config: TouchConfig,
	capture: TouchCapture,
	regions: Regions,
	t: f32,
	active: Option<ActiveTouch>,
	multi: Option<MultiTouch>,
	/// The last tap on the character, for double taps: when, where and on what.
	last_tap: Option<(f32, f32, f32, Zone)>,
	/// Pokes take turns between surprise and a giggle.
	poke_toggle: bool,
	/// Where the eyes look (gaze units) while a finger is near, and until when.
	look_target: (f32, f32),
	look_until: f32,
	look_weight: Spring,
	/// How much of the pleased, leaning-in look of being stroked shows, and its lean.
	pet_weight: Spring,
	pet_sway: Spring,
	pet_target_sway: f32,
	pet_is_cheek: bool,
}

impl Default for TouchEngine {
	fn default() -> Self {
		Self::new()
	}
}

impl TouchEngine {
	pub fn new() -> Self {
		Self {
			config: TouchConfig::default(),
			capture: TouchCapture::default(),
			regions: Regions::default(),
			t: 0.0,
			active: None,
			multi: None,
			last_tap: None,
			poke_toggle: false,
			look_target: (0.0, 0.0),
			look_until: -10.0,
			look_weight: Spring::new(0.0, 0.14),
			pet_weight: Spring::new(0.0, 0.22),
			pet_sway: Spring::new(0.0, 0.16),
			pet_target_sway: 0.0,
			pet_is_cheek: false,
		}
	}

	pub fn config(&self) -> TouchConfig {
		self.config
	}

	pub fn set_config(&mut self, config: TouchConfig) {
		self.config = config;
		if !config.enabled {
			self.active = None;
			self.multi = None;
			self.look_until = -10.0;
		}
	}

	pub fn set_capture(&mut self, capture: TouchCapture) {
		self.capture = capture;
		if self.capture.modal {
			// A panel opened: whatever the finger was doing to the character stops.
			if let Some(a) = &mut self.active {
				if a.route == Route::Character {
					a.route = Route::ConsumedWake;
				}
			}
			self.multi = None;
		}
	}

	pub fn regions(&self) -> Regions {
		self.regions
	}

	pub fn set_regions(&mut self, regions: Regions) {
		self.regions = regions;
	}

	/// A panel covers the bottom of the screen (the listening light hides under it).
	pub fn ui_covering_bottom(&self) -> bool {
		self.capture.modal
	}

	/// A finger is on the screen.
	pub fn touching(&self) -> bool {
		self.active.is_some()
	}

	/// Take one sample. `screen_sleeping`: the screen is dimmed or dark now.
	pub fn on_sample(&mut self, sample: TouchSample, screen_sleeping: bool, fx: &mut FxState) -> TouchOutput {
		let mut out = TouchOutput::default();
		if !self.config.enabled {
			return out;
		}
		let (x, y) = rotate_point(sample.x.clamp(0.0, 1.0), sample.y.clamp(0.0, 1.0), self.config.rotation);
		match sample.phase {
			Phase::Down => self.handle_down(sample.id, x, y, screen_sleeping, fx, &mut out),
			Phase::Move => self.handle_move(sample.id, x, y, fx, &mut out),
			Phase::Up => self.handle_up(sample.id, x, y, fx, &mut out),
			Phase::Cancel => self.handle_cancel(sample.id, fx),
		}
		out
	}

	fn handle_down(&mut self, id: u64, x: f32, y: f32, screen_sleeping: bool, fx: &mut FxState, out: &mut TouchOutput) {
		// A second finger on the character starts a pinch or a two-finger swipe; others are ignored.
		if let Some(primary) = &self.active {
			if self.multi.is_none() && primary.id != id && !self.capture.modal && primary.route == Route::Character && !primary.petting {
				self.multi = Some(MultiTouch {
					id1: primary.id,
					id2: id,
					start1: (primary.x, primary.y),
					start2: (x, y),
					pos1: (primary.x, primary.y),
					pos2: (x, y),
					start_dist: (x - primary.x).hypot(y - primary.y),
					fired: false,
				});
				fx.set_finger(None, false);
			}
			return;
		}

		if screen_sleeping {
			out.wake_screen = true;
			out.poke_director = true;
			if self.config.character_touch {
				out.reactions.push("touch_wake");
			}
			out.events.push(json!({"event": "touch_wake", "x": round3(x), "y": round3(y)}));
			fx.spawn_ripple(x, y, [0.58, 0.78, 1.0, 0.85]);
			self.active = Some(self.new_touch(id, Route::ConsumedWake, x, y));
			return;
		}

		let route = self.classify_route(x, y);
		let mut touch = self.new_touch(id, route, x, y);
		match route {
			Route::UiPanel | Route::UiPill => {
				let target = if route == Route::UiPanel { "panel" } else { "pill" };
				fx.spawn_ripple(x, y, [0.72, 0.84, 1.0, 0.6]);
				out.events.push(json!({"event": "ui_touch", "phase": "down", "target": target, "x": round3(x), "y": round3(y)}));
			}
			// Waits for the finger to lift (a tap, or a swipe down, closes the panel).
			Route::UiBackdrop => {}
			Route::EdgeBottom | Route::EdgeTop | Route::EdgeLeft => fx.spawn_ripple(x, y, [0.6, 0.78, 1.0, 0.5]),
			Route::Character => {
				if self.config.character_touch {
					let zone = self.regions.zone(x, y);
					touch.pet_zone = zone;
					self.look_at(x, y);
					let warm = matches!(zone, Zone::Head | Zone::Face);
					fx.set_finger(Some((x, y)), warm);
					fx.spawn_ripple(x, y, if warm { [1.0, 0.68, 0.84, 0.72] } else { [0.58, 0.78, 1.0, 0.68] });
					out.poke_director = true;
				}
			}
			Route::ConsumedWake => {}
		}
		self.active = Some(touch);
	}

	fn handle_move(&mut self, id: u64, x: f32, y: f32, fx: &mut FxState, out: &mut TouchOutput) {
		if let Some(m) = &mut self.multi {
			if id == m.id1 {
				m.pos1 = (x, y);
			} else if id == m.id2 {
				m.pos2 = (x, y);
			} else {
				return;
			}
			if !m.fired {
				let (d1x, d1y) = (m.pos1.0 - m.start1.0, m.pos1.1 - m.start1.1);
				let (d2x, d2y) = (m.pos2.0 - m.start2.0, m.pos2.1 - m.start2.1);
				let dist_delta = (m.pos2.0 - m.pos1.0).hypot(m.pos2.1 - m.pos1.1) - m.start_dist;
				let (avg_dx, avg_dy) = ((d1x + d2x) * 0.5, (d1y + d2y) * 0.5);
				// Both fingers going the same way, or apart.
				let parallel = d1x * d2x + d1y * d2y;
				let (cx, cy) = ((m.pos1.0 + m.pos2.0) * 0.5, (m.pos1.1 + m.pos2.1) * 0.5);
				if avg_dx.abs() >= SWIPE2_MIN_DIST && avg_dx.abs() > avg_dy.abs() * 1.45 && dist_delta.abs() < 0.08 && parallel > 0.0 {
					m.fired = true;
					fx.spawn_ripple(cx, cy, [0.58, 0.78, 1.0, 0.75]);
					let dir = if avg_dx < 0.0 { "left" } else { "right" };
					out.events.push(json!({"event": "touch_swipe2", "dir": dir, "x": round3(cx), "y": round3(cy)}));
				} else if dist_delta.abs() >= PINCH_MIN_DELTA && parallel <= 0.002 {
					m.fired = true;
					fx.spawn_sparkles(cx, cy, 5, false);
					let dir = if dist_delta > 0.0 { "out" } else { "in" };
					out.events.push(json!({"event": "touch_pinch", "dir": dir, "x": round3(cx), "y": round3(cy)}));
				}
			}
			return;
		}
		let Some(mut touch) = self.active.take() else { return };
		if touch.id != id {
			self.active = Some(touch);
			return;
		}
		let (dx, dy) = (x - touch.x, y - touch.y);
		let step = dx.hypot(dy);
		touch.total_dist += step;
		touch.x = x;
		touch.y = y;
		let (total_dx, total_dy) = (x - touch.start_x, y - touch.start_y);
		match touch.route {
			Route::ConsumedWake | Route::UiBackdrop => {}
			Route::UiPanel => {
				// Dragging inside the panel (a slider, a list): told often enough to follow the finger.
				if self.t - touch.last_ui_move >= UI_MOVE_INTERVAL {
					touch.last_ui_move = self.t;
					out.events.push(json!({
						"event": "ui_touch", "phase": "move", "target": "panel", "x": round3(x), "y": round3(y),
						"dx": round3(total_dx), "dy": round3(total_dy),
					}));
				}
			}
			Route::UiPill | Route::EdgeBottom => {
				// Up from the pill or the bottom edge opens the dock.
				if !touch.edge_swiped && total_dy <= -EDGE_SWIPE_MIN && total_dy.abs() > total_dx.abs() * 1.2 {
					touch.edge_swiped = true;
					let target = if touch.route == Route::UiPill { "pill" } else { "edge" };
					out.events.push(json!({"event": "ui_touch", "phase": "swipe", "target": target, "dir": "up", "x": round3(x), "y": round3(y)}));
				}
			}
			Route::EdgeTop => {
				if !touch.edge_swiped && total_dy >= EDGE_SWIPE_MIN && total_dy.abs() > total_dx.abs() * 1.2 {
					touch.edge_swiped = true;
					out.events.push(json!({"event": "ui_touch", "phase": "swipe", "target": "edge", "dir": "down", "x": round3(x), "y": round3(y)}));
				}
			}
			Route::EdgeLeft => {
				if !touch.edge_swiped && total_dx >= EDGE_SWIPE_MIN && total_dx.abs() > total_dy.abs() * 1.2 {
					touch.edge_swiped = true;
					out.events.push(json!({"event": "ui_touch", "phase": "swipe", "target": "edge", "dir": "right", "x": round3(x), "y": round3(y)}));
				}
			}
			Route::Character => {}
		}
		// A finger that starts in an edge's strip on the character (its head is near the top of a wide
		// screen) and moves some other way than the edge's swipe is stroking the character.
		if matches!(touch.route, Route::EdgeBottom | Route::EdgeTop | Route::EdgeLeft)
			&& !touch.edge_swiped
			&& touch.total_dist > TAP_MAX_DIST
			&& self.regions.zone(touch.start_x, touch.start_y) != Zone::Background
			&& !self.edge_swipe_way(touch.route, total_dx, total_dy)
		{
			touch.route = Route::Character;
			touch.pet_zone = self.regions.zone(touch.start_x, touch.start_y);
		}
		if touch.route == Route::Character {
			if self.config.character_touch {
				self.look_at(x, y);
				let zone = self.regions.zone(x, y);
				let pettable = matches!(zone, Zone::Head | Zone::Face);
				fx.set_finger(Some((x, y)), pettable || touch.petting);
				if pettable {
					touch.pet_dist += step;
					if dx.abs() > 0.008 {
						let sign = if dx > 0.0 { 1 } else { -1 };
						if touch.last_dx_sign != 0 && sign != touch.last_dx_sign {
							touch.reversals += 1;
						}
						touch.last_dx_sign = sign;
					}
					// A stroke: rubbing back and forth, or one long smooth stroke.
					if !touch.petting && (touch.pet_dist >= 0.075 || (touch.reversals >= 1 && touch.pet_dist >= 0.04)) {
						touch.petting = true;
						touch.pet_zone = zone;
						self.pet_is_cheek = zone == Zone::Face;
					}
					if touch.petting {
						// The head leans with the stroke, a little.
						let head_x = (self.regions.head[0] + self.regions.head[2]) * 0.5;
						self.pet_target_sway = ((x - head_x) * 2.2 + dx * 6.0).clamp(-0.45, 0.45);
						if self.t - touch.last_pet_fx >= 0.22 {
							touch.last_pet_fx = self.t;
							fx.spawn_hearts(x, y, 1);
							fx.spawn_sparkles(x, y, 2, true);
						}
						if self.t - touch.last_pet_reaction >= PET_REACTION_EVERY {
							touch.last_pet_reaction = self.t;
							out.reactions.push(if touch.pet_zone == Zone::Face { "cheek_rub" } else { "headpat" });
						}
						if !touch.pet_event_sent {
							touch.pet_event_sent = true;
							out.poke_director = true;
							out.events.push(json!({"event": "touch", "kind": "pet", "zone": touch.pet_zone.name(), "x": round3(x), "y": round3(y)}));
						}
					}
				}
			}
		}
		self.active = Some(touch);
	}

	/// Whether a finger's way so far is toward the edge's swipe (or could still become it).
	fn edge_swipe_way(&self, route: Route, dx: f32, dy: f32) -> bool {
		match route {
			Route::EdgeBottom => dy < 0.0 && dy.abs() >= dx.abs(),
			Route::EdgeTop => dy > 0.0 && dy.abs() >= dx.abs(),
			Route::EdgeLeft => dx > 0.0 && dx.abs() >= dy.abs(),
			_ => false,
		}
	}

	fn handle_up(&mut self, id: u64, x: f32, y: f32, fx: &mut FxState, out: &mut TouchOutput) {
		if let Some(m) = &self.multi {
			if id == m.id1 || id == m.id2 {
				self.multi = None;
				// The finger left behind does nothing when it lifts (a pinch is not a poke).
				if let Some(a) = &mut self.active {
					a.route = Route::ConsumedWake;
				}
				if self.active.as_ref().is_some_and(|a| a.id == id) {
					self.active = None;
				}
				fx.set_finger(None, false);
				return;
			}
		}
		let Some(touch) = self.active.take() else { return };
		if touch.id != id {
			self.active = Some(touch);
			return;
		}
		fx.set_finger(None, false);
		let duration = (self.t - touch.start_t).max(0.0);
		let (dx, dy) = (x - touch.start_x, y - touch.start_y);
		let displacement = dx.hypot(dy);
		let is_tap = touch.total_dist <= TAP_MAX_DIST && duration <= TAP_MAX_TIME && !touch.long_press_fired;
		match touch.route {
			Route::ConsumedWake => {}
			Route::UiPanel => {
				out.events.push(json!({"event": "ui_touch", "phase": "up", "target": "panel", "x": round3(x), "y": round3(y)}));
				if is_tap {
					out.events.push(json!({
						"event": "ui_touch", "phase": "tap", "target": "panel", "x": round3(touch.start_x), "y": round3(touch.start_y),
					}));
				} else if displacement >= SWIPE_MIN_DIST {
					out.events.push(json!({
						"event": "ui_touch", "phase": "swipe", "target": "panel", "dir": swipe_dir(dx, dy),
						"x": round3(x), "y": round3(y), "dx": round3(dx), "dy": round3(dy),
					}));
				}
			}
			Route::UiPill => {
				if !touch.edge_swiped {
					if is_tap {
						out.events.push(json!({
							"event": "ui_touch", "phase": "tap", "target": "pill", "x": round3(touch.start_x), "y": round3(touch.start_y),
						}));
					} else if displacement >= EDGE_SWIPE_MIN {
						out.events.push(json!({
							"event": "ui_touch", "phase": "swipe", "target": "pill", "dir": swipe_dir(dx, dy), "x": round3(x), "y": round3(y),
						}));
					}
				}
			}
			Route::UiBackdrop => {
				if is_tap || (displacement >= SWIPE_MIN_DIST && swipe_dir(dx, dy) == "down") {
					out.events.push(json!({"event": "ui_touch", "phase": "tap", "target": "backdrop", "x": round3(x), "y": round3(y)}));
				}
			}
			Route::EdgeBottom | Route::EdgeTop | Route::EdgeLeft => {
				// A tap near an edge, with no swipe, is a tap like any other.
				if !touch.edge_swiped && is_tap && self.config.character_touch {
					let zone = self.regions.zone(x, y);
					self.character_tap(x, y, zone, fx, out);
				}
			}
			Route::Character => {
				if !self.config.character_touch {
					return;
				}
				if touch.petting {
					// The end of a stroke: a last flourish.
					fx.spawn_hearts(x, y, 2);
					fx.spawn_sparkles(x, y, 3, true);
					self.look_until = self.t + LOOK_LINGER;
				} else if touch.long_press_fired {
					self.look_until = self.t + LOOK_LINGER;
				} else if is_tap {
					let zone = self.regions.zone(touch.start_x, touch.start_y);
					self.character_tap(touch.start_x, touch.start_y, zone, fx, out);
				} else if displacement >= SWIPE_MIN_DIST
					&& dy <= -SWIPE_MIN_DIST
					&& dy.abs() > dx.abs() * 1.4
					&& self.capture.edge_swipe
					&& touch.start_y > 0.65
				{
					// A long swipe up from the lower part of the screen opens the dock too.
					out.events.push(json!({"event": "ui_touch", "phase": "swipe", "target": "edge", "dir": "up", "x": round3(x), "y": round3(y)}));
				} else {
					self.look_until = self.t + LOOK_LINGER;
				}
			}
		}
	}

	fn handle_cancel(&mut self, id: u64, fx: &mut FxState) {
		if self.multi.as_ref().is_some_and(|m| m.id1 == id || m.id2 == id) {
			self.multi = None;
		}
		if self.active.as_ref().is_some_and(|a| a.id == id) {
			self.active = None;
			fx.set_finger(None, false);
		}
	}

	fn character_tap(&mut self, x: f32, y: f32, zone: Zone, fx: &mut FxState, out: &mut TouchOutput) {
		let is_double = self
			.last_tap
			.is_some_and(|(lt, lx, ly, lz)| self.t - lt <= DOUBLE_TAP_GAP && (x - lx).hypot(y - ly) <= DOUBLE_TAP_DIST && lz == zone);
		self.last_tap = if is_double { None } else { Some((self.t, x, y, zone)) };
		self.look_at(x, y);
		out.poke_director = true;
		if is_double {
			if zone == Zone::Background {
				fx.spawn_sparkles(x, y, 4, false);
			} else {
				out.reactions.push("poke_giggle");
				fx.spawn_hearts(x, y, 2);
				fx.spawn_sparkles(x, y, 5, true);
			}
			out.events.push(json!({"event": "touch", "kind": "double_tap", "zone": zone.name(), "x": round3(x), "y": round3(y)}));
			return;
		}
		let kind = match zone {
			Zone::Head => {
				out.reactions.push("headpat");
				fx.spawn_hearts(x, y, 1);
				fx.spawn_sparkles(x, y, 3, true);
				"tap"
			}
			Zone::Face => {
				self.poke_toggle = !self.poke_toggle;
				out.reactions.push(if self.poke_toggle { "poke_surprised" } else { "poke_giggle" });
				out.blink = true;
				fx.spawn_sparkles(x, y, 4, true);
				"poke"
			}
			Zone::Body => {
				self.poke_toggle = !self.poke_toggle;
				out.reactions.push(if self.poke_toggle { "poke_giggle" } else { "look_up" });
				fx.spawn_sparkles(x, y, 3, false);
				"poke"
			}
			Zone::Background => {
				fx.spawn_sparkles(x, y, 2, false);
				"tap"
			}
		};
		out.events.push(json!({"event": "touch", "kind": kind, "zone": zone.name(), "x": round3(x), "y": round3(y)}));
	}

	fn classify_route(&self, x: f32, y: f32) -> Route {
		if self.capture.modal {
			return if self.capture.panel.is_some_and(|r| in_rect(x, y, r)) { Route::UiPanel } else { Route::UiBackdrop };
		}
		if self.capture.pill.is_some_and(|r| in_rect(x, y, r)) {
			return Route::UiPill;
		}
		if self.capture.edge_swipe {
			if y >= EDGE_BOTTOM {
				return Route::EdgeBottom;
			}
			if y <= EDGE_TOP {
				return Route::EdgeTop;
			}
			if x <= EDGE_LEFT {
				return Route::EdgeLeft;
			}
		}
		Route::Character
	}

	fn new_touch(&self, id: u64, route: Route, x: f32, y: f32) -> ActiveTouch {
		ActiveTouch {
			id,
			route,
			start_x: x,
			start_y: y,
			x,
			y,
			start_t: self.t,
			total_dist: 0.0,
			last_dx_sign: 0,
			reversals: 0,
			pet_dist: 0.0,
			petting: false,
			pet_zone: Zone::Background,
			pet_event_sent: false,
			last_pet_fx: -10.0,
			last_pet_reaction: -10.0,
			long_press_fired: false,
			last_ui_move: -10.0,
			edge_swiped: false,
		}
	}

	/// Look at a point on the screen: from the character's own eyes, so the finger is followed wherever
	/// the character stands.
	fn look_at(&mut self, x: f32, y: f32) {
		let (ex, ey) = self.regions.eyes;
		self.look_target = (((x - ex) * 2.2).clamp(-1.0, 1.0), ((ey - y) * 2.4).clamp(-1.0, 1.0));
		self.look_until = self.t + LOOK_LINGER;
	}

	/// Move time on: long presses, and the eyes and the stroked look easing in and out.
	pub fn tick(&mut self, dt: f32, fx: &mut FxState) -> TouchOutput {
		let mut out = TouchOutput::default();
		let dt = dt.clamp(0.0, 0.1);
		self.t += dt;
		let mut petting = false;
		if let Some(touch) = &mut self.active {
			petting = touch.petting;
			if !touch.long_press_fired && !touch.petting && touch.total_dist <= TAP_MAX_DIST && self.t - touch.start_t >= LONG_PRESS_TIME {
				touch.long_press_fired = true;
				let (x, y) = (touch.x, touch.y);
				match touch.route {
					Route::UiPill | Route::UiPanel => {
						let target = if touch.route == Route::UiPill { "pill" } else { "panel" };
						out.events.push(json!({"event": "ui_touch", "phase": "long_press", "target": target, "x": round3(x), "y": round3(y)}));
					}
					Route::Character | Route::EdgeBottom | Route::EdgeTop | Route::EdgeLeft if self.config.character_touch => {
						touch.route = Route::Character;
						let zone = self.regions.zone(x, y);
						if matches!(zone, Zone::Head | Zone::Face) {
							// A hand resting on the head is a pat too.
							touch.petting = true;
							touch.pet_zone = zone;
							touch.pet_event_sent = true;
							touch.last_pet_reaction = self.t;
							self.pet_is_cheek = zone == Zone::Face;
							petting = true;
							out.reactions.push(if zone == Zone::Face { "cheek_rub" } else { "headpat" });
							out.poke_director = true;
							fx.spawn_hearts(x, y, 2);
							fx.spawn_sparkles(x, y, 3, true);
							out.events.push(json!({"event": "touch", "kind": "pet", "zone": zone.name(), "x": round3(x), "y": round3(y)}));
						} else {
							fx.spawn_sparkles(x, y, 3, false);
							out.events.push(json!({"event": "touch", "kind": "long_press", "zone": zone.name(), "x": round3(x), "y": round3(y)}));
						}
					}
					_ => {}
				}
			}
			if touch.route == Route::Character && self.config.character_touch {
				self.look_until = self.t + LOOK_LINGER;
			}
		}
		let looking = self.config.enabled && self.config.character_touch && self.t <= self.look_until && !self.capture.modal;
		self.look_weight.update(if looking { 1.0 } else { 0.0 }, dt);
		self.pet_weight.update(if petting { 1.0 } else { 0.0 }, dt);
		self.pet_sway.update(if petting { self.pet_target_sway } else { 0.0 }, dt);
		out
	}

	/// The eyes on the finger, and the look of being stroked (smiling, eyes closing happily, a blush,
	/// leaning into the hand), eased in and out over the character's own movement.
	pub fn apply_pose(&self, pose: &mut Pose) {
		let lw = self.look_weight.value.clamp(0.0, 1.0);
		if lw > 0.005 {
			pose.gaze_x = (pose.gaze_x * (1.0 - lw) + self.look_target.0 * lw).clamp(-1.0, 1.0);
			pose.gaze_y = (pose.gaze_y * (1.0 - lw) + self.look_target.1 * lw).clamp(-1.0, 1.0);
			pose.head_yaw = (pose.head_yaw + self.look_target.0 * 0.35 * lw).clamp(-1.0, 1.0);
			pose.head_pitch = (pose.head_pitch + self.look_target.1 * 0.28 * lw).clamp(-1.0, 1.0);
		}
		let pw = self.pet_weight.value.clamp(0.0, 1.0);
		if pw > 0.005 {
			pose.smile = (pose.smile + 0.55 * pw).clamp(-1.0, 1.0);
			pose.eye_smile = (pose.eye_smile + 0.72 * pw).clamp(0.0, 1.0);
			pose.cheek = (pose.cheek + if self.pet_is_cheek { 0.85 } else { 0.65 } * pw).clamp(0.0, 1.0);
			pose.head_roll = (pose.head_roll + self.pet_sway.value * pw).clamp(-1.0, 1.0);
			pose.head_pitch = (pose.head_pitch - 0.12 * pw).clamp(-1.0, 1.0);
		}
	}
}

fn swipe_dir(dx: f32, dy: f32) -> &'static str {
	if dx.abs() > dy.abs() {
		if dx > 0.0 { "right" } else { "left" }
	} else if dy > 0.0 {
		"down"
	} else {
		"up"
	}
}

fn round3(v: f32) -> f64 {
	((v as f64) * 1000.0).round() / 1000.0
}

#[cfg(test)]
mod tests {
	use super::*;

	fn down(x: f32, y: f32) -> TouchSample {
		TouchSample { id: 1, phase: Phase::Down, x, y }
	}
	fn mv(x: f32, y: f32) -> TouchSample {
		TouchSample { id: 1, phase: Phase::Move, x, y }
	}
	fn up(x: f32, y: f32) -> TouchSample {
		TouchSample { id: 1, phase: Phase::Up, x, y }
	}

	fn engine() -> TouchEngine {
		let mut e = TouchEngine::new();
		e.set_config(TouchConfig { enabled: true, ..TouchConfig::default() });
		e
	}

	#[test]
	fn touch_is_off_until_the_core_turns_it_on() {
		let mut e = TouchEngine::new();
		let mut fx = FxState::new(1);
		assert!(!e.config().enabled);
		let o = e.on_sample(down(0.5, 0.2), true, &mut fx);
		assert!(o.events.is_empty() && !o.wake_screen && o.reactions.is_empty(), "a device without touch never reacts");
		e.on_sample(up(0.5, 0.2), false, &mut fx);
		assert_eq!(fx.count(), 0);
	}

	#[test]
	fn zones_come_from_the_character() {
		let r = Regions::default();
		assert_eq!(r.zone(0.5, 0.1), Zone::Head);
		assert_eq!(r.zone(0.5, 0.3), Zone::Face);
		assert_eq!(r.zone(0.5, 0.7), Zone::Body);
		assert_eq!(r.zone(0.05, 0.4), Zone::Background);
		assert_eq!(r.zone(0.5, 0.19), Zone::Head, "the hairline");
		// A character standing to the right and small: its own boxes, through its camera.
		let boxes = ([300.0, 100.0, 500.0, 300.0], [340.0, 180.0, 460.0, 300.0], [250.0, 300.0, 550.0, 900.0]);
		let placed = Regions::from_boxes(boxes, (200.0, 500.0), 0.5, 1000.0, 1000.0);
		assert!((placed.head[0] - 0.55).abs() < 1e-4 && (placed.head[1] - 0.3).abs() < 1e-4, "{placed:?}");
		assert_eq!(placed.zone(0.6, 0.32), Zone::Head);
		assert_eq!(placed.zone(0.6, 0.38), Zone::Face);
		assert_eq!(placed.zone(0.6, 0.6), Zone::Body);
		assert_eq!(placed.zone(0.3, 0.38), Zone::Background, "where the fixed zones would have put a face");
		assert!((placed.eyes.0 - 0.6).abs() < 1e-4);
	}

	#[test]
	fn touching_a_sleeping_screen_wakes_it_and_does_nothing_else() {
		let mut e = engine();
		let mut fx = FxState::new(1);
		let o = e.on_sample(down(0.5, 0.3), true, &mut fx);
		assert!(o.wake_screen && o.poke_director);
		assert_eq!(o.events[0]["event"], "touch_wake");
		assert_eq!(o.reactions, vec!["touch_wake"]);
		let o = e.on_sample(up(0.5, 0.3), false, &mut fx);
		assert!(o.events.is_empty() && o.reactions.is_empty(), "lifting the waking finger is not a poke");
	}

	#[test]
	fn stroking_the_head_is_a_pat_with_hearts_and_a_pleased_look() {
		let mut e = engine();
		let mut fx = FxState::new(2);
		e.on_sample(down(0.45, 0.1), false, &mut fx);
		let (mut events, mut reactions) = (Vec::new(), Vec::new());
		for &(x, y) in &[(0.52, 0.1), (0.58, 0.11), (0.48, 0.1), (0.42, 0.11), (0.55, 0.1)] {
			e.tick(0.08, &mut fx);
			let o = e.on_sample(mv(x, y), false, &mut fx);
			events.extend(o.events);
			reactions.extend(o.reactions);
		}
		assert_eq!(events.len(), 1, "one event per stroke: {events:?}");
		assert_eq!((events[0]["kind"].as_str(), events[0]["zone"].as_str()), (Some("pet"), Some("head")));
		assert!(reactions.contains(&"headpat"));
		assert!(fx.count() > 1);
		let mut pose = Pose::default();
		e.tick(0.1, &mut fx);
		e.apply_pose(&mut pose);
		assert!(pose.smile > 0.2 && pose.eye_smile > 0.2 && pose.cheek > 0.2, "{pose:?}");
		e.on_sample(up(0.55, 0.1), false, &mut fx);
		for _ in 0..40 {
			e.tick(0.05, &mut fx);
		}
		let mut pose = Pose::default();
		e.apply_pose(&mut pose);
		assert!(pose.smile < 0.05, "the pleased look fades when the hand lifts");
	}

	#[test]
	fn a_long_press_on_the_head_is_a_pat_and_elsewhere_a_long_press() {
		let mut e = engine();
		let mut fx = FxState::new(3);
		e.on_sample(down(0.5, 0.1), false, &mut fx);
		let mut out = TouchOutput::default();
		for _ in 0..8 {
			let o = e.tick(0.1, &mut fx);
			out.events.extend(o.events);
			out.reactions.extend(o.reactions);
		}
		assert_eq!(out.events.len(), 1);
		assert_eq!(out.events[0]["kind"], "pet");
		assert_eq!(out.reactions, vec!["headpat"]);
		assert!(e.on_sample(up(0.5, 0.1), false, &mut fx).events.is_empty());
		e.on_sample(down(0.5, 0.7), false, &mut fx);
		let mut events = Vec::new();
		for _ in 0..8 {
			events.extend(e.tick(0.1, &mut fx).events);
		}
		assert_eq!(events[0]["kind"], "long_press");
		assert_eq!(events[0]["zone"], "body");
	}

	#[test]
	fn a_poke_on_the_face_blinks_and_the_eyes_follow_the_finger() {
		let mut e = engine();
		let mut fx = FxState::new(3);
		e.on_sample(down(0.6, 0.3), false, &mut fx);
		e.tick(0.06, &mut fx);
		let o = e.on_sample(up(0.6, 0.3), false, &mut fx);
		assert!(o.blink);
		assert_eq!((o.events[0]["kind"].as_str(), o.events[0]["zone"].as_str()), (Some("poke"), Some("face")));
		assert_eq!(o.reactions, vec!["poke_surprised"]);
		let mut pose = Pose::default();
		for _ in 0..10 {
			e.tick(0.04, &mut fx);
		}
		e.apply_pose(&mut pose);
		assert!(pose.gaze_x > 0.1, "looks to its right, where the finger was: {}", pose.gaze_x);
		// Pokes take turns.
		e.tick(1.0, &mut fx);
		e.on_sample(down(0.4, 0.3), false, &mut fx);
		assert_eq!(e.on_sample(up(0.4, 0.3), false, &mut fx).reactions, vec!["poke_giggle"]);
	}

	#[test]
	fn a_double_tap_giggles_once() {
		let mut e = engine();
		let mut fx = FxState::new(4);
		e.on_sample(down(0.5, 0.6), false, &mut fx);
		e.tick(0.05, &mut fx);
		let first = e.on_sample(up(0.5, 0.6), false, &mut fx);
		assert_eq!(first.events[0]["kind"], "poke");
		e.tick(0.15, &mut fx);
		e.on_sample(down(0.51, 0.61), false, &mut fx);
		e.tick(0.05, &mut fx);
		let second = e.on_sample(up(0.51, 0.61), false, &mut fx);
		assert_eq!(second.events[0]["kind"], "double_tap");
		assert_eq!(second.reactions, vec!["poke_giggle"]);
	}

	#[test]
	fn an_open_panel_takes_every_touch_and_a_tap_outside_closes_it() {
		let mut e = engine();
		let mut fx = FxState::new(4);
		e.set_capture(TouchCapture { modal: true, panel: Some([0.05, 0.45, 0.95, 0.98]), pill: None, edge_swipe: false });
		let d = e.on_sample(down(0.5, 0.7), false, &mut fx);
		assert_eq!((d.events[0]["event"].as_str(), d.events[0]["target"].as_str()), (Some("ui_touch"), Some("panel")));
		let u = e.on_sample(up(0.5, 0.7), false, &mut fx);
		assert!(u.events.iter().any(|e| e["phase"] == "tap" && e["target"] == "panel"));
		assert!(u.reactions.is_empty());
		// Over the character's face, outside the panel: closes it, and the character is not poked.
		e.on_sample(down(0.5, 0.3), false, &mut fx);
		let u = e.on_sample(up(0.5, 0.3), false, &mut fx);
		assert_eq!(u.events.len(), 1);
		assert_eq!(u.events[0]["target"], "backdrop");
		assert!(u.reactions.is_empty());
	}

	#[test]
	fn dragging_in_the_panel_is_told_but_not_too_often() {
		let mut e = engine();
		let mut fx = FxState::new(4);
		e.set_capture(TouchCapture { modal: true, panel: Some([0.0, 0.4, 1.0, 1.0]), pill: None, edge_swipe: false });
		e.on_sample(down(0.2, 0.7), false, &mut fx);
		let mut moves = 0;
		for i in 0..20 {
			e.tick(0.01, &mut fx);
			moves += e.on_sample(mv(0.2 + i as f32 * 0.02, 0.7), false, &mut fx).events.len();
		}
		assert!((5..=8).contains(&moves), "{moves} moves told in 0.2 s");
		let u = e.on_sample(up(0.6, 0.7), false, &mut fx);
		assert!(u.events.iter().any(|e| e["phase"] == "swipe" && e["dir"] == "right"));
	}

	#[test]
	fn the_pill_and_swipes_from_the_edges_open_the_controls() {
		let mut e = engine();
		let mut fx = FxState::new(5);
		e.set_capture(TouchCapture { modal: false, panel: None, pill: Some([0.32, 0.91, 0.68, 0.98]), edge_swipe: true });
		e.on_sample(down(0.5, 0.94), false, &mut fx);
		let o = e.on_sample(up(0.5, 0.94), false, &mut fx);
		assert_eq!((o.events[0]["target"].as_str(), o.events[0]["phase"].as_str()), (Some("pill"), Some("tap")));
		for (from, to, dir) in [((0.15, 0.95), (0.16, 0.84), "up"), ((0.5, 0.03), (0.5, 0.15), "down"), ((0.03, 0.5), (0.16, 0.51), "right")] {
			e.on_sample(down(from.0, from.1), false, &mut fx);
			let o = e.on_sample(mv(to.0, to.1), false, &mut fx);
			assert_eq!((o.events[0]["target"].as_str(), o.events[0]["dir"].as_str()), (Some("edge"), Some(dir)));
			assert!(e.on_sample(up(to.0, to.1), false, &mut fx).events.is_empty(), "one swipe, told once");
		}
		// Edges off (a panel's own swipes): the bottom of the screen is the character's.
		e.set_capture(TouchCapture { edge_swipe: false, pill: None, ..TouchCapture::default() });
		e.on_sample(down(0.5, 0.95), false, &mut fx);
		assert_eq!(e.on_sample(up(0.5, 0.95), false, &mut fx).events[0]["event"], "touch");
	}

	#[test]
	fn two_fingers_pinch_and_swipe_and_lift_without_poking() {
		let mut e = engine();
		let mut fx = FxState::new(6);
		let s = |id, phase, x, y| TouchSample { id, phase, x, y };
		e.on_sample(s(1, Phase::Down, 0.45, 0.5), false, &mut fx);
		e.on_sample(s(2, Phase::Down, 0.55, 0.5), false, &mut fx);
		let p = e.on_sample(s(2, Phase::Move, 0.72, 0.5), false, &mut fx);
		assert_eq!((p.events[0]["event"].as_str(), p.events[0]["dir"].as_str()), (Some("touch_pinch"), Some("out")));
		assert!(e.on_sample(s(1, Phase::Up, 0.45, 0.5), false, &mut fx).events.is_empty());
		assert!(e.on_sample(s(2, Phase::Up, 0.72, 0.5), false, &mut fx).events.is_empty());

		e.on_sample(s(10, Phase::Down, 0.6, 0.45), false, &mut fx);
		e.on_sample(s(11, Phase::Down, 0.65, 0.55), false, &mut fx);
		let mut events = Vec::new();
		for sample in [s(10, Phase::Move, 0.51, 0.45), s(11, Phase::Move, 0.56, 0.55), s(10, Phase::Move, 0.42, 0.45), s(11, Phase::Move, 0.47, 0.55)] {
			events.extend(e.on_sample(sample, false, &mut fx).events);
		}
		assert_eq!(events.len(), 1);
		assert_eq!((events[0]["event"].as_str(), events[0]["dir"].as_str()), (Some("touch_swipe2"), Some("left")));
		e.on_sample(s(10, Phase::Up, 0.42, 0.45), false, &mut fx);
		e.on_sample(s(11, Phase::Up, 0.47, 0.55), false, &mut fx);
		assert!(!e.touching());
	}

	#[test]
	fn a_head_in_the_top_strip_can_still_be_stroked_and_the_strip_still_swipes() {
		let mut e = engine();
		let mut fx = FxState::new(11);
		// A wide screen: the head reaches the top edge.
		e.set_regions(Regions { head: [0.4, 0.02, 0.6, 0.2], face: [0.44, 0.08, 0.56, 0.2], body: [0.3, 0.2, 0.7, 1.0], eyes: (0.5, 0.12) });
		e.on_sample(down(0.5, 0.05), false, &mut fx);
		let mut events = Vec::new();
		for &x in &[0.53, 0.56, 0.52, 0.47, 0.44, 0.5] {
			e.tick(0.05, &mut fx);
			events.extend(e.on_sample(mv(x, 0.05), false, &mut fx).events);
		}
		assert!(events.iter().any(|e| e["kind"] == "pet" && e["zone"] == "head"), "{events:?}");
		e.on_sample(up(0.5, 0.05), false, &mut fx);
		// Beside the head, the strip opens the status sheet.
		e.on_sample(down(0.2, 0.03), false, &mut fx);
		let o = e.on_sample(mv(0.21, 0.15), false, &mut fx);
		assert_eq!((o.events[0]["target"].as_str(), o.events[0]["dir"].as_str()), (Some("edge"), Some("down")));
		e.on_sample(up(0.21, 0.15), false, &mut fx);
		// And from the head too, straight down.
		e.on_sample(down(0.5, 0.05), false, &mut fx);
		let o = e.on_sample(mv(0.5, 0.17), false, &mut fx);
		assert_eq!(o.events.first().and_then(|e| e["dir"].as_str()), Some("down"));
		e.on_sample(up(0.5, 0.17), false, &mut fx);
		// A long press there is a pat.
		e.on_sample(down(0.5, 0.05), false, &mut fx);
		let mut events = Vec::new();
		for _ in 0..8 {
			events.extend(e.tick(0.1, &mut fx).events);
		}
		assert!(events.iter().any(|e| e["kind"] == "pet"), "{events:?}");
	}

	#[test]
	fn a_panel_opening_mid_touch_stops_the_character_reacting() {
		let mut e = engine();
		let mut fx = FxState::new(7);
		e.on_sample(down(0.5, 0.3), false, &mut fx);
		e.set_capture(TouchCapture { modal: true, panel: Some([0.0, 0.5, 1.0, 1.0]), ..TouchCapture::default() });
		let o = e.on_sample(up(0.5, 0.3), false, &mut fx);
		assert!(o.events.is_empty() && o.reactions.is_empty());
	}

	#[test]
	fn a_cancelled_touch_is_forgotten() {
		let mut e = engine();
		let mut fx = FxState::new(8);
		e.on_sample(down(0.5, 0.3), false, &mut fx);
		e.on_sample(TouchSample { id: 1, phase: Phase::Cancel, x: 0.5, y: 0.3 }, false, &mut fx);
		assert!(!e.touching());
		assert!(e.on_sample(up(0.5, 0.3), false, &mut fx).events.is_empty());
	}

	#[test]
	fn character_touch_off_leaves_only_the_controls() {
		let mut e = TouchEngine::new();
		e.set_config(TouchConfig { enabled: true, character_touch: false, ..TouchConfig::default() });
		let mut fx = FxState::new(9);
		e.on_sample(down(0.5, 0.3), false, &mut fx);
		let o = e.on_sample(up(0.5, 0.3), false, &mut fx);
		assert!(o.events.is_empty() && o.reactions.is_empty());
		// A dark screen still wakes, but the character does not start.
		let o = e.on_sample(down(0.5, 0.3), true, &mut fx);
		assert!(o.wake_screen && o.reactions.is_empty());
	}

	#[test]
	fn a_panel_mounted_upside_down_is_turned_back() {
		let mut e = TouchEngine::new();
		e.set_config(TouchConfig { enabled: true, rotation: 180, ..TouchConfig::default() });
		let mut fx = FxState::new(10);
		e.on_sample(down(0.5, 0.9), false, &mut fx);
		let r = e.on_sample(up(0.5, 0.9), false, &mut fx);
		assert_eq!(r.events[0]["zone"], "head");
	}
}
