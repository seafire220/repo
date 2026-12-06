# Notes for Claude

- The **Lite** tier (ESP32-P4 firmware) lives in **seafire220/repo-lite**. What both tiers share stays here:
  Character Studio (and its exporter for Lite's puppet file), the `.char` format, the animation library
  (`stage/motions/library.json`) and the original animation director (`stage/`). Lite keeps a copy of the files
  it takes from here (its `shared/`, refreshed with its `tools/sync_shared.py`): when changing one of them here,
  say so in the commit, so Lite's copy is refreshed. These include Lite's puppet format
  (`docs/40-lite-puppet-format.md`) and its test character (`studio/fixtures/lite/`, remade by
  `studio/lite_fixture.py` and `stage/tools/lite_frames.py`, never by hand), with the animation director's
  recording (`director.json` there, from `stage/src/lite_trace.rs`). That recording's test fails when the director's
  output changes: after a deliberate change, write it again (`LITE_TRACE_WRITE=1 cargo test --release lite_trace`)
  for Lite to follow.

- Before adding, moving, renaming or removing any file in `device/` or `tvbox/`, read
  `ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md` and follow it: system files reach devices already sold only if the
  update build lists them (`device/release.py`), the device's updater knows where they go
  (`device/updater/companion-update.py`), and the card installers put them on new cards. The tests in
  `core/tests/test_device_files.py` check this.
- Pushing changes to `.github/workflows/` while a card-image build runs is safe (its release is made when it
  starts), but a build told to publish at once may then need publishing by hand: docs/32-updates.md, "Working
  on a branch".
