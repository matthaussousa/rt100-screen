# rt100-screen

Open-source tools for the **Epomaker RT100** keyboard's 240×240 screen, made on macOS and
reverse-engineered from the official EPOMAKER Driver v4. With them you can:

- send images and GIFs to the photo area, and keep the built-in clock and CPU/temperature widgets fed,
  without the Epomaker app;
- patch the screen firmware: battery percentage, DD/MM/YYYY date, a centred layout with no photo,
  and RAM next to CPU;
- flash and restore both chips over USB with the official update protocol.

| Stock firmware | `rt100_patch.py --centered --date` |
|---|---|
| ![stock](docs/preview-stock.png) | ![centered](docs/preview-centered.png) |

The images are rendered by running the firmware's own drawing code in an emulator
(`tools/preview_screen.py`).

> **Not affiliated with Epomaker.** Flashing modified firmware is at your own risk. A tested restore
> path exists (see [RESTORE.md](RESTORE.md)), but read it before you flash anything.
> Only tested on the RT100 (device id 1379, keyboard v108, screen oledv104), wired, on macOS.

## Setup

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python rt100_flash.py info     # device id 1379, keyboard v108, screen oledv104
.venv/bin/python rt100_flash.py fetch    # stock firmware, needed to patch and to restore
```

- Connect the keyboard with the **USB cable**. The 2.4G dongle and Bluetooth can't carry these commands.
- Quit the EPOMAKER Driver first: only one program can use the keyboard at a time.
- macOS asks for **Input Monitoring** permission for your terminal the first time.
- Epomaker's firmware isn't included in this repo. `fetch` downloads it from the server the official
  driver uses, and keeps it only if the SHA-256 sums match. If your Python rejects that server's
  self-signed certificate, download the URL it prints yourself, then run
  `rt100_flash.py fetch --zip FILE`.

## Screen content (stock firmware)

```sh
.venv/bin/python rt100.py image photo.png          # 162x173 photo area
.venv/bin/python rt100.py gif anim.gif             # up to 56 frames
.venv/bin/python rt100.py time                     # set the clock from the Mac
.venv/bin/python rt100.py daemon --interval 15     # keep clock, CPU, RAM and temperature updated
.venv/bin/python rt100.py dashboard --interval 15  # render a custom dashboard into the photo area
```

The CPU temperature on Apple Silicon comes from [macmon](https://github.com/vladkens/macmon)
(`brew install macmon`). The keyboard shows it in its TEMP field, which is really its weather slot.

### Run the daemon in the background (macOS)

A LaunchAgent starts the daemon at login and restarts it if it stops (for example when the
keyboard is unplugged). Save this as `~/Library/LaunchAgents/com.rt100-screen.daemon.plist`,
replacing `/path/to/rt100-screen` with this folder:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.rt100-screen.daemon</string>
  <key>ProgramArguments</key>
  <array>
    <string>/path/to/rt100-screen/.venv/bin/python</string><string>-u</string>
    <string>/path/to/rt100-screen/rt100.py</string><string>daemon</string><string>--interval</string><string>15</string>
  </array>
  <key>WorkingDirectory</key><string>/path/to/rt100-screen</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>/tmp/rt100-daemon.log</string>
  <key>StandardErrorPath</key><string>/tmp/rt100-daemon.log</string>
</dict>
</plist>
```

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.rt100-screen.daemon.plist  # start (and at every login)
launchctl bootout gui/$(id -u)/com.rt100-screen.daemon                                 # stop, e.g. before flashing
launchctl print gui/$(id -u)/com.rt100-screen.daemon | grep state                      # status; errors go to /tmp/rt100-daemon.log
```

`PATH` includes Homebrew so the daemon finds `macmon`. Stop the daemon before you flash firmware
or open the EPOMAKER Driver: only one program can use the keyboard at a time.

## Custom screen firmware

```sh
.venv/bin/python rt100_patch.py --centered --date          # writes firmware-custom/firmwareOledFile.custom.bin
.venv/bin/python rt100_flash.py flash-screen firmware-custom/firmwareOledFile.custom.bin
.venv/bin/python rt100.py daemon --interval 15
```

| Option | Effect |
|---|---|
| `--date` | Header date as DD/MM/YYYY instead of YYYY/MM/DD. |
| `--battery` | Battery % where the weekday name was: the real level on battery, `CHG` while charging. |
| `--centered` | No photo area or divider lines. Clock, date, battery, connection, TEMP, CPU and RAM centred. |
| `--glyph C PNG` / `--heart` | Replace a 16×32 digit glyph (demo). |

### Make your own layout

The centred layout is just one example. Every element's position is in one table at the top of the
layout section in [`rt100_patch.py`](rt100_patch.py):

```python
POSITIONS = {
    "clock": (80, 10),          # top-left x, y on the 240x240 screen
    "date": (50, 48),
    "battery_text": (58, 86),
    "battery_icon": (122, 88),
    "connection": (99, 124),
    "temp_label": (26, 168),
    "temp": (6, 194),
    "cpu_label": (99, 160),
    "cpu": (96, 194),
    "ram_label": (179, 160),
    "ram": (176, 194),
}
```

1. Change the numbers. The element sizes are listed above the table; avoid overlaps.
2. Build: `rt100_patch.py --centered --date`. Positions off the screen are rejected.
3. Check without the keyboard: `python tools/preview_screen.py firmware-custom/firmwareOledFile.custom.bin preview.png`
   draws exactly what the firmware will draw.
4. Flash it with `rt100_flash.py flash-screen`. If you don't like it, rebuild and flash again, or `restore --screen`.

To move something that isn't in the table, find its draw call in the firmware and add its
`movs` sites to `LAYOUT`. The "How it works" section below and the comments in `rt100_patch.py`
explain how.

Only the screen chip is modified; the keyboard chip is never patched. To go back to stock, run
`rt100_flash.py restore --screen`.

## How it works

### USB protocol
VID `0x3151`, PID `0x4015` (wired). Interface 2 (usage page `0xFFFF`, usage 2) takes 64-byte
feature reports. Byte 7 is `0xFF - sum(bytes 0..6)`.

| Cmd | Meaning |
|---|---|
| `A5` / `25` | Image init / image data: 56 bytes per packet, RGB565 big-endian, frame transposed. |
| `28` | Clock. |
| `22` | System info. The screen only shows CPU % (byte 16). |
| `2A` | Weather: byte 8 is the value shown as TEMP. |
| `80` / `AD` / `8F` | Keyboard version / screen version / device id. |
| `7F 55 AA 55 AA`, `BA C0..C2` | Keyboard chip firmware update (bootloader PID `0x4016`). |
| `30 55 AA 55 AA`, `31`, `B1` | Screen chip firmware update, sent through the keyboard. |

On macOS, hidapi drops a leading `0x00` byte, which is taken as the report ID. `rt100.HidDev` always
prefixes the report ID; without it, firmware chunks that start with zero get corrupted.

### Screen firmware (`firmwareOledFile.bin`, Thumb-1)
- File offset `X` runs at `0x01000200 + X`; the first 64 KiB is the bootloader and is never flashed.
- The drawing primitives (`fill_rect`, `draw_bitmap`, `draw_char`, `draw_string`) take the
  colour, data and font on the stack. Glyphs are 1-bit and stored column by column.
- The keyboard chip forwards only a fixed status message to the screen chip: battery, connection,
  temperature, CPU. RAM has no slot, so the patched firmware shares the CPU byte: the Mac sends CPU
  as `0..100` and RAM as `128 + value`, and the hook keeps the last value of each.
- The patches are coordinate moves, calls turned into no-ops, and small hand-assembled routines,
  placed in an unused gap (`0x10140`) and over the now-unused photo code (`0x10CB0`).
  `rt100_patch.py` checks every original byte before changing it.

Other tools:
- `tools/preview_screen.py` renders what a firmware image draws (needs `requirements-dev.txt`).
- `tools/emulate_battery_hook.py` runs the battery hook alone.

## Tests

```sh
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

The tests need no keyboard. The ones that use the stock firmware are skipped until you run `fetch`.

## Contributing

Contributions from anyone are welcome: no permission needed, any experience level.

- **Layouts:** share your `POSITIONS` table and a preview PNG.
- **Other keyboards:** support for other Epomaker screens (or other RT100 firmware versions), or
  testing on Linux and Windows.
- **Firmware:** new elements, fonts or widgets; RE notes about the screen or keyboard chip.
- **Bugs and ideas:** open an issue, even if you don't have a fix.

Fork, make your change, run `python -m pytest -q`, and open a pull request. Every pull request is
reviewed, and is merged only after the maintainer ([@matthaussousa](https://github.com/matthaussousa))
approves it. If your change touches the
firmware, include a `tools/preview_screen.py` render and say whether you tested it on a real keyboard.
Please don't commit Epomaker firmware files (`*.bin`, `*.zip`); `.gitignore` already blocks them.

## Credits
[strodgers/epomaker-controller](https://github.com/strodgers/epomaker-controller) (MIT) was the
starting reference for the image protocol. Everything else was worked out from the official
driver and the firmware.

## License
[MIT](LICENSE)
