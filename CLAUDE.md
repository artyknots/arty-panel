# arty-panel

Stream Deck–style panel: CrowPanel 5" ESP32-S3 (DIS07050H, board V3.0) (`firmware/`) + Python PC agent (`host/`).

- The panel only displays buttons: all actions and config live in the host. Don't put action logic in firmware.
- Protocol changes must update `docs/protocol.md`, `firmware/src/link.cpp` and `host/src/arty_host/protocol.py` together.
- Host tests: `cd host && pytest`. Firmware build: `cd firmware && .venv/Scripts/pio.exe run`, from PowerShell (pioarduino refuses Git Bash). One build at a time; display driver notes are in `docs/idf5-migration.md`.
- PlatformIO lives in the repo at `firmware/.venv/Scripts/pio.exe`. It is not on `PATH`: call it by that path, and don't search for `pio` outside the workspace.
- Bump `VERSION` (the only place) with every user-visible change: minor for a feature, patch for a fix.
- Work on `main`; don't create a branch unless asked.
- Serial is UART0 through a CH340: nothing else may print to `Serial` except protocol JSON (logs are tolerated but noisy).
