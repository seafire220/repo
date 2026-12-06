//! A recording of the animation director for Lite (seafire220/repo-lite), which rewrites it in C++ and must
//! reproduce it: the test character (studio/fixtures/lite/fixture.inp) through a scripted conversation
//! (director-script.jsonl there), every setting the stage gives the puppet, frame by frame, and every event.
//!
//! It runs the same parts in the same order as `StageApp::draw` and `StageApp::handle` in main.rs do for an
//! Inochi2D puppet (seed 1, the default), leaving out what has no bearing on the settings: the window, touch, live
//! tracking, overlays, backgrounds and effects. Keep it in step with them.
//!
//! The test checks the recording (director.json there) still matches. After changing the director on purpose,
//! write it again, then refresh Lite's copy (its tools/sync_shared.py):
//!
//!     LITE_TRACE_WRITE=1 cargo test --release lite_trace

use serde_json::{json, Value};

use crate::behaviour::{Behaviour, State};
use crate::control::{Command, Script};
use crate::director::Director;
use crate::mapping::Mapper;
use crate::motion::{Library, Motion, Start};
use crate::overrides::Overrides;
use crate::puppet_info::PuppetInfo;
use crate::speech::Speech;

const DT: f32 = 1.0 / 30.0;
const SECONDS: f32 = 45.0;
const FIXTURE: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../studio/fixtures/lite");

struct Sim {
	info: PuppetInfo,
	mapper: Mapper,
	behaviour: Behaviour,
	motion: Motion,
	speech: Speech,
	director: Director,
	overrides: Overrides,
	frame: usize,
	events: Vec<Value>,
}

impl Sim {
	fn emit(&mut self, event: Value) {
		self.events.push(json!([self.frame, event]));
	}

	fn react(&mut self, reactions: &[&'static str]) {
		for name in reactions {
			if self.motion.react(name) {
				self.emit(json!({"event": "gesture", "name": name, "cause": "reaction"}));
			}
		}
	}

	/// As `StageApp::handle`, for the commands that move the character.
	fn handle(&mut self, command: Command) {
		match command {
			Command::Mouth(level) => self.behaviour.set_mouth(level),
			Command::State(state) => {
				if state != State::Speaking {
					self.speech.stop();
				}
				if state != self.behaviour.state() {
					self.behaviour.set_state(state);
					self.emit(json!({"event": "state", "state": state.name()}));
					let reactions = self.director.on_state(state);
					self.react(&reactions);
				}
			}
			Command::Clock(hour) => self.director.set_clock(hour),
			Command::Poke => {
				let reactions = self.director.poke();
				self.react(&reactions);
			}
			Command::Heard(level) => self.director.hear(level),
			Command::Temperament(energy, expressiveness) => {
				self.director.set_temperament(energy, expressiveness);
				self.motion.set_expressiveness(expressiveness);
			}
			Command::GesturesOff(names) => self.motion.set_disabled(&names),
			Command::Look(x, y) => self.behaviour.set_look(x, y),
			Command::Blink => self.behaviour.blink_now(),
			Command::Set(name, value, ease) => {
				if !self.overrides.set(&name, value, ease) {
					self.emit(json!({"event": "error", "message": format!("this puppet has no parameter '{name}'")}));
				}
			}
			Command::Unset(name, ease) => self.overrides.clear(&name, ease),
			Command::ClearAll(ease) => self.overrides.clear_all(ease),
			Command::Emotion(name, intensity) => match self.motion.set_emotion(&name, intensity) {
				Ok(started) => {
					self.emit(json!({"event": "emotion", "emotion": name, "intensity": intensity}));
					if let Some(g) = started {
						self.emit(json!({"event": "gesture", "name": g, "cause": "emotion"}));
					}
				}
				Err(e) => self.emit(json!({"event": "error", "message": e})),
			},
			Command::Gesture(name, intensity) => match self.motion.play(&name, intensity) {
				Ok(Start::Now) => self.emit(json!({"event": "gesture", "name": name, "cause": "command"})),
				Ok(Start::Instead(i)) => {
					let played = self.motion.clip_name(i).to_string();
					self.emit(json!({"event": "gesture", "name": name, "cause": "command", "played": played}))
				}
				Ok(Start::Queued) => self.emit(json!({"event": "gesture_waiting", "name": name})),
				Ok(Start::Skipped(why)) => {
					self.emit(json!({"event": "gesture_skipped", "name": name, "cause": "command", "why": why}))
				}
				Err(e) => self.emit(json!({"event": "error", "message": e})),
			},
			Command::RandomGestures(on) => self.motion.set_random(on),
			Command::Perform(perf) => self.speech.start(perf),
			Command::Syllable(k) => {
				for (name, strength) in self.speech.syllable(k) {
					match self.motion.suggest(&name, strength) {
						Ok(Start::Now) => self.emit(json!({"event": "gesture", "name": name, "cause": "speech"})),
						Ok(Start::Instead(i)) => {
							let played = self.motion.clip_name(i).to_string();
							self.emit(json!({"event": "gesture", "name": name, "cause": "speech", "played": played}))
						}
						Ok(Start::Skipped(why)) => {
							self.emit(json!({"event": "gesture_skipped", "name": name, "cause": "speech", "why": why}))
						}
						_ => {}
					}
				}
			}
			other => panic!("the director's recording does not use {other:?}"),
		}
	}

	/// As `StageApp::draw`, up to the settings it gives the puppet.
	fn frame(&mut self, dt: f32) -> Vec<f32> {
		let direction = self.director.update(dt);
		self.react(&direction.reactions);
		for (name, strength) in &direction.responses {
			match self.motion.suggest(name, *strength) {
				Ok(Start::Now) | Ok(Start::Instead(_)) => {
					self.emit(json!({"event": "gesture", "name": name, "cause": "listening"}))
				}
				Ok(Start::Skipped(why)) => {
					self.emit(json!({"event": "gesture_skipped", "name": name, "cause": "listening", "why": why}))
				}
				_ => {}
			}
		}
		// An Inochi2D puppet closes its eyes by fading drawn lids.
		self.behaviour.set_smooth_eyelids(false);
		self.motion.set_smooth_eyelids(false);
		self.motion.set_idle(&direction.idle, direction.mood_share);
		self.motion.set_pace(direction.pace);
		self.motion.set_resting(direction.resting);
		let (energy, beats) = self.motion.style();
		self.behaviour.set_style(energy * direction.liveliness, beats);
		self.behaviour.set_drowsy(direction.drowsy);
		let mut pose = self.behaviour.update(dt);
		if let Some((g, cause)) = self.motion.apply(dt, &mut pose, self.behaviour.state(), true) {
			self.emit(json!({"event": "gesture", "name": g, "cause": cause}));
		}
		self.speech.apply(dt, self.behaviour.state() == State::Speaking, &mut pose);
		let mut values = self.mapper.resolve(&pose);
		self.overrides.apply(dt, &mut values);
		// Every setting, in the puppet's order: its default unless set.
		self.info
			.params
			.iter()
			.map(|p| values.iter().find(|(name, _)| *name == p.name).map(|(_, v)| v.x).unwrap_or(p.defaults[0]))
			.collect()
	}
}

/// The recording: the settings each frame and the events, as `director.json` holds it.
pub fn record() -> Value {
	let inp = std::fs::read(format!("{FIXTURE}/fixture.inp")).expect("the test character");
	let text = std::fs::read_to_string(format!("{FIXTURE}/director-script.jsonl")).expect("the script");
	let info = crate::puppet_info::read(&inp).expect("the test character's settings");
	let mapper = Mapper::auto(&info);
	let mut behaviour = Behaviour::new(1);
	behaviour.set_idle_motion(true);
	let mut motion = Motion::new(Library::builtin(), |key| mapper.drives(key), 1);
	motion.set_variation(true);
	let overrides = Overrides::new(&info.params);
	let mut sim = Sim {
		info,
		mapper,
		behaviour,
		motion,
		speech: Speech::new(),
		director: Director::new(),
		overrides,
		frame: 0,
		events: Vec::new(),
	};
	let mut script = Script::parse(&text).expect("the script reads");
	let mut t = 0.0f32;
	let mut frames = Vec::new();
	while t < SECONDS {
		t += DT;
		for command in script.take_due(t) {
			sim.handle(command);
		}
		let values = sim.frame(DT);
		frames.push(Value::from(values.iter().map(|v| ((*v as f64) * 1e5).round() / 1e5).collect::<Vec<f64>>()));
		sim.frame += 1;
	}
	json!({
		"note": "Made by stage/src/lite_trace.rs in the main project (LITE_TRACE_WRITE=1 cargo test --release lite_trace); do not edit.",
		"dt": DT,
		"seed": 1,
		"script": "director-script.jsonl",
		"params": sim.info.params.iter().map(|p| p.name.clone()).collect::<Vec<_>>(),
		"values": frames,
		"events": sim.events,
	})
}

#[cfg(test)]
mod tests {
	use super::*;

	#[test]
	fn lite_trace_matches_the_recording() {
		let now = record();
		let path = format!("{FIXTURE}/director.json");
		if std::env::var_os("LITE_TRACE_WRITE").is_some() {
			std::fs::write(&path, serde_json::to_string(&now).unwrap() + "\n").expect("write the recording");
			return;
		}
		let kept: Value = serde_json::from_str(&std::fs::read_to_string(&path).expect("studio/fixtures/lite/director.json"))
			.expect("the recording reads");
		let how = "the animation director no longer gives what Lite's recording holds; if that is meant, write it again \
		           with LITE_TRACE_WRITE=1 cargo test --release lite_trace, and refresh Lite's copy";
		assert_eq!(now["params"], kept["params"], "{how}");
		assert_eq!(now["events"], kept["events"], "{how}");
		let (a, b) = (now["values"].as_array().unwrap(), kept["values"].as_array().unwrap());
		assert_eq!(a.len(), b.len(), "{how}");
		for (i, (x, y)) in a.iter().zip(b).enumerate() {
			for (u, v) in x.as_array().unwrap().iter().zip(y.as_array().unwrap()) {
				let (u, v) = (u.as_f64().unwrap(), v.as_f64().unwrap());
				assert!((u - v).abs() <= 2e-5, "frame {i}: {u} against {v}: {how}");
			}
		}
	}

	#[test]
	fn the_recording_shows_the_character_alive() {
		let r = record();
		let events = r["events"].as_array().unwrap();
		let started: Vec<&str> = events.iter().filter(|e| e[1]["event"] == "gesture").map(|e| e[1]["name"].as_str().unwrap()).collect();
		// Looked up when spoken to, waved and nodded when asked, made gestures and idle actions of its own.
		assert!(started.contains(&"look_up") && started.contains(&"wave"), "{started:?}");
		assert!(events.iter().any(|e| e[1]["cause"] == "idle"), "{events:?}");
		assert!(events.iter().any(|e| e[1]["event"] == "gesture_waiting" || e[1]["cause"] == "queued" || started.contains(&"nod")));
	}
}
