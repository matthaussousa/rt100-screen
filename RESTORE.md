# RT100 recovery

The stock firmware (keyboard **v108**, screen **oledv104**, device id **1379**) goes in
`firmware-official/`: get it **before** you flash anything with `python rt100_flash.py fetch`.
`rt100_flash.py verify` checks it against the stored SHA-256 sums.

Both chips keep their bootloader in the first 64 KiB of flash. Updates never write that part
(the official driver and this tool both skip it), so a bad flash can be redone.

Run all of these from `rt100-screen/`, with the keyboard on the **USB cable**, the 2.4G dongle unplugged,
and the EPOMAKER Driver **closed**.

## 1. Screen broken or garbled, keyboard still types
```
.venv/bin/python rt100_flash.py restore --screen
```
The official app cannot fix this case: it refuses to update a screen that reports no version.

## 2. Keyboard broken (keys dead, or it shows up as USB PID 0x4016)
```
.venv/bin/python rt100_flash.py restore --keyboard
```
If that fails, use the official tool:
**EPOMAKER Driver v4 → Rescue Mode → device ID `1379`**. It downloads v108 and flashes it
through the same bootloader.

## 3. Everything back to stock
```
.venv/bin/python rt100_flash.py restore
```

## If a flash stops halfway
Do not unplug. Run the same `restore` command again: the bootloader is still there and waits for a
new image. Unplugging is OK only after that also fails. After you plug it back in, the chip should
come up in its bootloader.

## Last resort
If the keyboard is not detected at all, not even as PID 0x4016, the bootloader itself is damaged.
No update path writes it, so this should not happen. Only a hardware programmer (SWD) on the board,
or Epomaker support, can fix it.
