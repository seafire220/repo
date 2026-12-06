# Lite's puppet file (`.lpup`)

Lite, the budget tier ([seafire220/repo-lite](https://github.com/seafire220/repo-lite)), draws the character in
software on an ESP32-P4. Character Studio makes Lite's copy of every character it makes, `visual/lite.lpup` in the
same `.char` file (decision D-088), from the finished Standard puppet (`visual/puppet.inp`), which it does not
change. `studio/lite_export.py` writes it; Lite's stage reads it.

The copy holds the same character, moving the same way: the same parts and meshes, the same movements per
setting, the same joints and the same hair physics, worked out by the same rule as Standard's renderer (Inox2D),
so Lite and Standard show the same thing frame for frame. Only how it is stored differs, so the chip can use the
file where it lies in memory without unpacking it:

- each part's picture is cut down to the area its mesh uses, stored premultiplied (colours already multiplied by
  their opacity), in 8 bits per pixel with a palette of 256 colours when that is as good as the original (40 dB or
  better), otherwise in 16-bit colour with an 8-bit opacity;
- each part's movements are whole numbers (16 bits) with a scale per movement: at most a few thousandths of a
  pixel from the original (`studio/lite_export.py` checks this at 200 random poses every time it writes one);
- the drawing order is worked out once, by the exporter.

What Lite does not draw, the exporter refuses (so a character never looks wrong on Lite): parts masked by other
parts, blend modes other than normal, tinted parts, nodes locked to the root or pinned to a mesh, node kinds other
than plain nodes, parts and simple physics, settings with two axes and settings that change the drawing order.
Characters made from a picture by Character Studio use none of them. For one that does, the `.char` is made
without a Lite copy, and the report says why.

Sizes, on the test characters: 12 to 17 parts, 1,100 to 2,500 points, 1,900 to 4,100 triangles, 0.3 to 1.2
million texels; 0.2 to 1.6 MB a file.

## Layout

All numbers are little-endian.

| Bytes | What |
|---|---|
| 0–3 | `LPUP` |
| 4–7 | format version, 1 (unsigned 32-bit) |
| 8–11 | the index's length in bytes (unsigned 32-bit); the index is padded with spaces so the data starts on a 16-byte boundary |
| 12–15 | the data block's length in bytes (unsigned 32-bit), padded with zeros to a multiple of 16 |
| 16– | the index: UTF-8 JSON, described below |
| after the index | the data block: the arrays the index points to, each at an offset (`at`) from the start of the block, aligned to 4 bytes (pictures and palettes to 16) |

The file's length is exactly 16 + the index's length + the data block's length; a reader refuses any other.

## The index

```json
{
  "format": 1,
  "name": "Aria",
  "bounds": [x0, y0, x1, y1],
  "physics": {"pixels_per_meter": 1000.0, "gravity": 9.8},
  "params": [{"name": "ParamAngleX", "min": -30.0, "max": 30.0, "default": 0.0, "keys": [0.0, 0.5, 1.0]}],
  "nodes": [{"name": "Root", "parent": -1, "trans": [0, 0, 0], "rot": [0, 0, 0], "scale": [1, 1],
             "moves": [{"param": 14, "kind": "rz", "values": [-0.1, 0.0, 0.1]}]}],
  "parts": [{"name": "24_face_base", "node": 7, "texture": 3, "opacity": 1.0,
             "points": 196, "at": 1024, "uvs": 2592, "triangles": 334, "indices": 4160,
             "deforms": [{"param": 7, "scale": 0.0006, "keys": [5168, -1, 5952]}],
             "fades": [{"param": 0, "values": [0.0, 1.0]}]}],
  "order": [0, 1, 2],
  "pendulums": [{"node": 9, "param": 10, "model": "rigid", "map": "angle_length", "gravity": 9.8,
                 "length": 126.0, "frequency": 1.0, "angle_damping": 0.5, "length_damping": 0.5,
                 "output_scale": [3.0, 1.0], "local_only": false}],
  "textures": [{"width": 243, "height": 233, "encoding": "p8", "at": 81920, "palette": 138560, "colours": 256}]
}
```

- **bounds**: where the parts are in the rest pose, in the puppet's units (the box a camera frames).
- **params**: the settings, in the puppet's order. `keys` are the key positions as shares of the range (from 0 to
  1, increasing). A setting's value `v` is clamped to the range, and lies `t` of the way from key `i` to key
  `i + 1`: with `n = (v - min) / (max - min)`, `i` is the first key pair whose upper key is at least `n` (the last
  pair if none is), and `t = clamp((n - keys[i]) / (keys[i+1] - keys[i]), 0, 1)`. Every value bound to a setting
  (a movement, a joint's move, a fade) blends linearly between its values at keys `i` and `i + 1`; a setting with
  one key always gives its first value.
- **nodes**: the joints, parents before children (`parent` is an index into this list, -1 for the root). Each has
  its own translation, rotation (radians, about x, y and z) and scale, and `moves` add to them by setting: `tx`,
  `ty`, `tz` and `rx`, `ry`, `rz` add the blended value; `sx`, `sy` multiply by it. A node's transform is
  translate · rotate x · rotate y · rotate z · scale (4 by 4); its place on the canvas is its parent's times its
  own.
- **parts**: the drawn pieces, each the child of node `node` (its own node, which never moves by itself).
  - `points` points as 32-bit floats (x, y) at `at`, in the node's units; texture positions as 32-bit floats
    (u, v, from 0 to 1 across the part's own picture) at `uvs`; `triangles` triangles as three 16-bit point
    numbers each at `indices`.
  - `deforms`: per setting, an offset for every point at each key, as 16-bit signed (dx, dy) pairs at the key's
    `at`, times `scale`; -1 for a key that moves nothing (all zeros). Every deform adds its blended offset to the
    points.
  - A part's points on the canvas: (its points + all its deforms' offsets), then its node's transform (with z = 0).
  - `opacity` times each fade's blended value is how opaque the part is.
- **order**: the parts' numbers, back to front.
- **pendulums**: the hair physics, Inox2D's simple physics (below).
- **textures**: one picture per part. `p8`: one byte per texel at `at` (rows top to bottom, no padding), each the
  number of a palette entry; the palette (`colours` entries of 4 bytes, R, G, B, A) at `palette`; entry 0 is
  transparent. `rgb565a8`: 16-bit colour per texel at `at` (red in the top 5 bits, then green in 6, blue in 5) and
  one byte of opacity per texel at `alpha`; a 5- or 6-bit value is widened to 8 bits by repeating its top bits
  (`r8 = r5 << 3 | r5 >> 2`, `g8 = g6 << 2 | g6 >> 4`). `rgba8`: 4 bytes per texel (only from `--exact`, for
  tests). All are premultiplied: no colour is above its texel's opacity.

## Drawing

For each part in `order` whose opacity is above zero: each triangle, its corners placed as above and then by the
camera, filled with the part's picture at the corners' texture positions (bilinear, or nearest at the lowest
quality), blended over what is there: `out = src × opacity + out × (1 − src.a × opacity)`. Standard's camera
shows a box (the bounds, or a closer shot) at `0.94 × min(width / box width, height / box height)` pixels per unit,
the box's middle in the middle of the screen, y down.

## The hair physics

Each pendulum swings from its node's place on the canvas (`local_only`: its own translation instead), and sets its
setting every frame (replacing what the animation set), as in Inox2D:

- `g = gravity × physics.pixels_per_meter × physics.gravity`. Time advances in steps of at most 0.01 s, each one
  classical Runge-Kutta step; a step that would give a value that is not a finite number is not taken.
- **rigid**: the angle `θ = atan2(−(bob − anchor).x, (bob − anchor).y)`; `θ' = ω`,
  `ω' = −(g / length) sin θ − ω × angle_damping × 2 √(g / length)`; then `bob = anchor + (−sin θ, cos θ) × length`.
- **spring**: the bob's position and velocity, pulled down by `g` and back towards `length − g / k` from the anchor
  by a spring `k = (2π × frequency)²`, damped across and along (Inox2D's own formula, including its use of the
  velocity in the damping's second terms).
- The bob starts at the canvas origin, still.
- Output: the bob in the node's own space (`local_only`: as it is) gives a direction `d` (normalised) and
  `length_share = |bob − anchor| / length`. `angle_length`: `(atan2(−d.x, d.y) / π, length_share)`;
  `length_angle`: the two swapped; `xy`: `d × length_share − (0, 1)`, with y negated; `yx`: that swapped. Times
  `output_scale`; a one-axis setting takes the first number.

`studio/lite_export.py` has the reference for all of this in Python (`LitePuppet`, `Physics`), and
`studio/fixtures/lite/` a made-up test character with what Lite must make of it (`lite_fixture.py`): where each
part is and how opaque in a set of poses, the hair's settings while the head turns, and how Standard's stage
draws each pose (`stage/tools/lite_frames.py`). Lite's tests read them from its copy.
