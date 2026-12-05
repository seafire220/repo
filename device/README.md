# device/

What turns Raspberry Pi OS into the device, and the tools that build, check and release it: the card-image
builder (`build-image.sh`) and checker (`check-image.sh`), the installer (`install.sh`), the system services
and settings, the updater, the release tool (`release.py`) and the release desk (`release-desk/`). The
system files here are shared by both kinds of device: the Pi and the TV box (`tvbox/`).

> **Adding, moving or removing a file here?** Read
> **[ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md](../ADDING-FILES-FOR-THE-PI-OR-TV-BOX.md)** first: a system file reaches
> devices already sold only if the updates list it.

How updates are made and delivered: [docs/32-updates.md](../docs/32-updates.md).
