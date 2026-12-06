//! The stage run as on a device, and what it drew looked at.
//!
//! Each test makes its own puppet of plain shapes, runs the stage built with these tests in a virtual display
//! (Xvfb, with Mesa's software OpenGL) and reads the frames it captures. Where the stage cannot open its window
//! (not on Linux, no Xvfb, or no OpenGL for it) a test says so and passes, unless STAGE_DRAWING_TESTS=required
//! (the tests workflow sets it): then it fails. Each test leaves its puppet, frames and the stage's output in
//! the target folder's tmp/drawing/ to look at.

use std::fs;
use std::io::{BufRead, BufReader, Cursor, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdout, Command, Stdio};
use std::time::{Duration, Instant};

use image::{ImageFormat, Rgb, RgbImage, Rgba, RgbaImage};
use serde_json::{json, Value};

/// The window: 480 x 640.
const SIZE: (u32, u32) = (480, 640);
/// The background colour asked for: --background 202028.
const BACKGROUND: [u8; 3] = [0x20, 0x20, 0x28];
/// The two shapes in the composite.
const RED: [u8; 3] = [200, 40, 40];
const GREEN: [u8; 3] = [40, 160, 60];
/// A background picture, all one colour: the same blue as the background colour, so a mix of the two keeps it.
const PICTURE: [u8; 3] = [232, 132, 40];

/// The four corners of the window, where nothing of the puppet is drawn.
const CORNERS: [(u32, u32); 4] = [(0, 0), (SIZE.0 - 1, 0), (0, SIZE.1 - 1), (SIZE.0 - 1, SIZE.1 - 1)];
/// Inside the red shape and inside the green one. The puppet is 200 x 200 units with its middle at the origin;
/// the stage fits it to 94% of the window's width, so it covers x 14 to 466 and y 94 to 546, red on the left.
const IN_RED: (u32, u32) = (127, 320);
const IN_GREEN: (u32, u32) = (353, 320);

#[test]
fn the_background_colour_stays_behind_a_puppet_with_a_composite() {
	let Some(display) = Xvfb::start() else { return };
	let dir = folder("background-colour");
	let puppet = dir.join("shapes.inp");
	fs::write(&puppet, composite_puppet()).unwrap();
	// The first frame, and one long after the first composite was drawn.
	let Some(frames) = run_stage(&display, &dir, &puppet, &["--background", "202028"], &[0.0, 0.5]) else { return };
	for (frame, when) in frames.iter().zip(["the first frame", "a later frame"]) {
		for corner in CORNERS {
			expect(frame, corner, opaque(BACKGROUND), &format!("the background colour in {when}"), &dir);
		}
		expect(frame, IN_RED, opaque(RED), &format!("the red shape in {when}"), &dir);
		expect(frame, IN_GREEN, opaque(GREEN), &format!("the green shape in {when}"), &dir);
	}
}

#[test]
fn a_background_picture_shows_behind_a_puppet_with_a_composite() {
	let Some(display) = Xvfb::start() else { return };
	let dir = folder("background-picture");
	let puppet = dir.join("shapes.inp");
	fs::write(&puppet, composite_puppet()).unwrap();
	let picture = dir.join("picture.png");
	RgbImage::from_pixel(64, 64, Rgb(PICTURE)).save(&picture).unwrap();
	let options = ["--background", "202028", "--background-picture", picture.to_str().unwrap()];
	// The picture fades in over its first 0.6 seconds: half way, and then all of it.
	let Some(frames) = run_stage(&display, &dir, &puppet, &options, &[0.3, 1.0]) else { return };
	for corner in CORNERS {
		fading_in(&frames[0], corner, &dir);
		expect(&frames[1], corner, opaque(PICTURE), "the background picture", &dir);
	}
	expect(&frames[1], IN_RED, opaque(RED), "the red shape", &dir);
	expect(&frames[1], IN_GREEN, opaque(GREEN), "the green shape", &dir);
}

/// A puppet of two plain shapes in a composite: a red oblong on the left and a green one on the right, a square
/// of 200 x 200 puppet units together, its middle at the origin. An Inochi2D puppet file (.inp): "TRNSRTS\0",
/// the puppet as JSON, then its textures (PNG).
fn composite_puppet() -> Vec<u8> {
	let still = json!({"trans": [0.0, 0.0, 0.0], "rot": [0.0, 0.0, 0.0], "scale": [1.0, 1.0]});
	let part = |uuid: u32, name: &str, texture: u32, [x0, y0, x1, y1]: [f32; 4]| {
		json!({
			"uuid": uuid, "name": name, "type": "Part", "enabled": true, "zsort": 0.0, "transform": still,
			"lockToRoot": false, "blend_mode": "Normal", "tint": [1.0, 1.0, 1.0], "screenTint": [0.0, 0.0, 0.0],
			"opacity": 1.0, "textures": [texture, u32::MAX, u32::MAX],
			"mesh": {
				"verts": [x0, y0, x1, y0, x1, y1, x0, y1],
				"uvs": [0.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 1.0],
				"indices": [0, 1, 2, 0, 2, 3],
				"origin": [0.0, 0.0]
			}
		})
	};
	let composite = json!({
		"uuid": 2, "name": "shapes", "type": "Composite", "enabled": true, "zsort": 0.0, "transform": still,
		"lockToRoot": false, "blend_mode": "Normal", "tint": [1.0, 1.0, 1.0], "screenTint": [0.0, 0.0, 0.0],
		"opacity": 1.0,
		"children": [part(3, "red", 0, [-100.0, -100.0, 0.0, 100.0]), part(4, "green", 1, [0.0, -100.0, 100.0, 100.0])]
	});
	let root = json!({
		"uuid": 1, "name": "Root", "type": "Node", "enabled": true, "zsort": 0.0, "transform": still,
		"lockToRoot": false, "children": [composite]
	});
	let payload = json!({
		"meta": {"name": "Shapes in a composite", "version": "1.0"},
		"physics": {"pixelsPerMeter": 1000.0, "gravity": 9.8},
		"param": [],
		"nodes": root
	})
	.to_string();

	let mut file = b"TRNSRTS\0".to_vec();
	file.extend((payload.len() as u32).to_be_bytes());
	file.extend(payload.as_bytes());
	let textures = [png(RED), png(GREEN)];
	file.extend(b"TEX_SECT");
	file.extend((textures.len() as u32).to_be_bytes());
	for texture in textures {
		file.extend((texture.len() as u32).to_be_bytes());
		file.push(0); // PNG
		file.extend(texture);
	}
	file
}

/// A small PNG all of one colour.
fn png([r, g, b]: [u8; 3]) -> Vec<u8> {
	let mut bytes = Vec::new();
	RgbaImage::from_pixel(16, 16, Rgba([r, g, b, 255])).write_to(&mut Cursor::new(&mut bytes), ImageFormat::Png).unwrap();
	bytes
}

fn opaque([r, g, b]: [u8; 3]) -> [u8; 4] {
	[r, g, b, 255]
}

/// An empty folder for a test, in the target folder (left there afterwards).
fn folder(name: &str) -> PathBuf {
	let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join("drawing").join(name);
	let _ = fs::remove_dir_all(&dir);
	fs::create_dir_all(&dir).unwrap();
	dir
}

/// Run the stage on the puppet in the display, holding still with time stepped 0.02 seconds a frame, and
/// return the frames captured at these stage times; None (said why) where it cannot open its window here.
fn run_stage(display: &Xvfb, dir: &Path, puppet: &Path, options: &[&str], at: &[f32]) -> Option<Vec<RgbaImage>> {
	let frames = dir.join("frames");
	let times = at.iter().map(f32::to_string).collect::<Vec<_>>().join(",");
	let exit_after = (at.iter().fold(0.0f32, |a, &b| a.max(b)) + 0.1).to_string();
	let mut child = Command::new(env!("CARGO_BIN_EXE_stage"))
		.arg(puppet)
		.args(["--size", &format!("{}x{}", SIZE.0, SIZE.1), "--still", "--no-stdin", "--fixed-dt", "0.02"])
		.args(["--capture-dir", frames.to_str().unwrap(), "--capture-at", &times, "--exit-after", &exit_after])
		.args(options)
		.env("DISPLAY", &display.name)
		.env("LIBGL_ALWAYS_SOFTWARE", "1")
		.env_remove("WAYLAND_DISPLAY")
		.stdin(Stdio::null())
		.stdout(fs::File::create(dir.join("stdout.txt")).unwrap())
		.stderr(fs::File::create(dir.join("stderr.txt")).unwrap())
		.spawn()
		.expect("the stage starts");
	let deadline = Instant::now() + Duration::from_secs(120);
	let status = loop {
		if let Some(status) = child.try_wait().unwrap() {
			break status;
		}
		if Instant::now() > deadline {
			let _ = child.kill();
			let _ = child.wait();
			panic!("the stage did not stop within two minutes (see {})", dir.display());
		}
		std::thread::sleep(Duration::from_millis(50));
	};

	let stdout = fs::read_to_string(dir.join("stdout.txt")).unwrap_or_default();
	let stderr = fs::read_to_string(dir.join("stderr.txt")).unwrap_or_default();
	let events: Vec<Value> = stdout.lines().filter_map(|line| serde_json::from_str(line).ok()).collect();
	// Ready: its window, OpenGL and renderer are made. Before that, it is this computer that cannot draw.
	if !events.iter().any(|e| e["event"] == "ready") {
		return cannot_draw(&format!("the stage could not open its window ({status}):\n{stdout}{stderr}"));
	}
	assert!(status.success(), "the stage stopped with {status}:\n{stdout}\n{stderr}");
	let problems: Vec<&Value> = events.iter().filter(|e| e["event"] == "error" || e["event"] == "fatal").collect();
	assert!(problems.is_empty(), "the stage reported {problems:?}");
	let frames = (0..at.len())
		.map(|i| {
			let path = frames.join(format!("frame_{i:03}.png"));
			image::open(&path).unwrap_or_else(|e| panic!("no frame at {}: {e}", path.display())).to_rgba8()
		})
		.collect();
	Some(frames)
}

/// The pixel at (x, y) is this colour (within 2 in each channel, red, green, blue and alpha).
fn expect(frame: &RgbaImage, (x, y): (u32, u32), want: [u8; 4], what: &str, dir: &Path) {
	let found = frame.get_pixel(x, y).0;
	assert!(
		found.iter().zip(want).all(|(a, b)| a.abs_diff(b) <= 2),
		"{what} at ({x}, {y}) is {found:?}, not {want:?} (frames in {})",
		dir.display()
	);
}

/// The pixel at (x, y) is the picture part way through fading in over the background colour (and not over
/// anything else, transparent black say): opaque, the same share of the picture in red and in green, and the
/// blue they share.
fn fading_in(frame: &RgbaImage, (x, y): (u32, u32), dir: &Path) {
	let [r, g, b, a] = frame.get_pixel(x, y).0;
	let share = (r as f32 - BACKGROUND[0] as f32) / (PICTURE[0] as f32 - BACKGROUND[0] as f32);
	let green = BACKGROUND[1] as f32 + share * (PICTURE[1] as f32 - BACKGROUND[1] as f32);
	assert!(
		(0.1..0.9).contains(&share) && (g as f32 - green).abs() <= 3.0 && b.abs_diff(BACKGROUND[2]) <= 2 && a >= 253,
		"the picture fading in over the background colour at ({x}, {y}) is {:?}: not between {:?} and {:?} \
		 (frames in {})",
		[r, g, b, a],
		opaque(BACKGROUND),
		opaque(PICTURE),
		dir.display()
	);
}

/// A virtual display, stopped when dropped.
struct Xvfb {
	name: String,
	child: Child,
	_announced: BufReader<ChildStdout>,
}

impl Xvfb {
	/// Start one, or say why there is none and return None (a failure where STAGE_DRAWING_TESTS=required).
	fn start() -> Option<Xvfb> {
		if !cfg!(target_os = "linux") {
			return cannot_draw("the stage is drawn in a virtual display only on Linux");
		}
		let started = Command::new("Xvfb")
			.args(["-displayfd", "1", "-screen", "0", "800x1000x24", "-nolisten", "tcp"])
			.stdin(Stdio::null())
			.stdout(Stdio::piped())
			.stderr(Stdio::null())
			.spawn();
		let mut child = match started {
			Ok(child) => child,
			Err(e) => return cannot_draw(&format!("Xvfb cannot be started ({e})")),
		};
		// It writes its display's number once it is ready.
		let mut announced = BufReader::new(child.stdout.take().unwrap());
		let mut number = String::new();
		let _ = announced.read_line(&mut number);
		let number = number.trim().to_string();
		if number.is_empty() || !number.chars().all(|c| c.is_ascii_digit()) {
			let _ = child.kill();
			let _ = child.wait();
			return cannot_draw("Xvfb did not start");
		}
		Some(Xvfb { name: format!(":{number}"), child, _announced: announced })
	}
}

impl Drop for Xvfb {
	fn drop(&mut self) {
		let _ = self.child.kill();
		let _ = self.child.wait();
	}
}

/// Nothing can be drawn here: say why, and pass (return None), or fail where STAGE_DRAWING_TESTS=required.
fn cannot_draw<T>(why: &str) -> Option<T> {
	if std::env::var("STAGE_DRAWING_TESTS").as_deref() == Ok("required") {
		panic!("{why}\n(and STAGE_DRAWING_TESTS=required)");
	}
	// Straight to the terminal: the test harness keeps back what a passing test prints.
	let _ = writeln!(std::io::stderr(), "skipped, nothing drawn: {why} (STAGE_DRAWING_TESTS=required makes this a failure)");
	None
}
