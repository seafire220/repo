# Notes for Claude

- Before adding, moving, renaming or removing any file in `device/` or `tvbox/`, read
  `ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md` and follow it: system files reach devices already sold only if the
  update build lists them (`device/release.py`), the device's updater knows where they go
  (`device/updater/companion-update.py`), and the card installers put them on new cards. The tests in
  `core/tests/test_device_files.py` check this.
- Pushing changes to `.github/workflows/` while a card-image build runs is safe (its release is made when it
  starts), but a build told to publish at once may then need publishing by hand: docs/32-updates.md, "Working
  on a branch".
