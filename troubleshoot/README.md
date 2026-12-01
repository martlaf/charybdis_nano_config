# tools

`keyprobe.py` records raw key-scan edges from a half's USB log and measures switch chatter, to debug flaky keys and choose debounce values.

## Quickstart

1. Build firmware with `CONFIG_ZMK_LOG_LEVEL_DBG=y` and the `zmk-usb-logging` snippet (already in `build.yaml` and `config/charybdis.conf`). Set both `CONFIG_ZMK_KSCAN_DEBOUNCE_*_MS` to 0 to see raw chatter.
2. Flash a half, plug it in over USB, then `python3 -I troubleshoot/keyprobe.py capture --out ~/half.log`. Each half logs only its own keys.
3. Type many presses on each key, press Ctrl-C, then run `analyze` (one key), `settle` (chatter per key) or `tune` (replay candidate debounce values).
