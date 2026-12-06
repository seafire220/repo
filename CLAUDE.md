# Notes for Claude

- The **Lite** tier (ESP32-P4 firmware) lives entirely in **seafire220/repo-lite**, with its own version of
  Character Studio (Character Studio Lite). Nothing of Lite's belongs here, and nothing here changes for Lite:
  Standard's Character Studio, `.char` files, devices and card images are Standard's alone (D-089). Lite keeps a
  pinned copy of what it takes from here (the animation library and Character Studio's picture-to-puppet steps:
  its `shared/`) and records Standard's behaviour from a checkout of this project (its `tools/record_standard/`):
  when changing one of those files here, say so in the commit, so Lite follows.

- Before adding, moving, renaming or removing any file in `device/` or `tvbox/`, read
  `ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md` and follow it: system files reach devices already sold only if the
  update build lists them (`device/release.py`), the device's updater knows where they go
  (`device/updater/companion-update.py`), and the card installers put them on new cards. The tests in
  `core/tests/test_device_files.py` check this.
- Pushing changes to `.github/workflows/` while a card-image build runs is safe (its release is made when it
  starts), but a build told to publish at once may then need publishing by hand: docs/32-updates.md, "Working
  on a branch".
