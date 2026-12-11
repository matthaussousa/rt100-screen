"""Flash / restore RT100 firmware, mirroring the official EPOMAKER Driver v4 upgrade code exactly.

Sources in the driver bundle (dist/js):
  keyboard  ("usb")  : index.*.js  class uc  (upgradeFirmware / boot_usb), offset 65536 from ef0a2b57.js
  screen    ("oled") : 84fa03f2.js class B   (enterBoot / upgrade), offset 65536

Both images keep their bootloader in the first 64 KiB, which is never sent, so a failed flash of the
part after it can be retried from the bootloader.
"""
import argparse
import hashlib
import sys
import time
from pathlib import Path

import rt100

OFFICIAL = Path(__file__).parent / "firmware-official" / "unpacked"
SHA256 = {  # v108 / oledv104, dev_id 1379, as downloaded from api2.rongyuan.tech
    "firmwareFile.bin": "d675866528a9302de9cea808abf75d37456a88e1fe988aad91d4d9b73e4a1245",
    "firmwareOledFile.bin": "a9a2c4287b6f29008c961446f9442c757c34c6fe5a84d6204cdd9739451a7274",
}
APP_OFFSET = 0x10000
CHUNK = 64
BOOT_PID = 0x4016  # "helpRY5088_YC3121" in the driver's boot-device list


def msg(data: bytes, checksum: bool = True) -> bytes:
    """Driver's ___encodeCmd: pad, then byte 7 = 0xFF - sum(bytes 0..6) for 'Bit7' messages."""
    buf = bytearray(bytes(data).ljust(CHUNK, b"\0"))
    if checksum:
        buf[7] = rt100.checksum(buf)
    return bytes(buf)


def chunks(app: bytes) -> list[bytes]:
    return [app[i:i + CHUNK].ljust(CHUNK, b"\0") for i in range(0, len(app), CHUNK)]


def app_part(path: Path) -> bytes:
    fw = path.read_bytes()
    if len(fw) <= APP_OFFSET:
        raise SystemExit(f"{path}: too small to be an RT100 image ({len(fw)} bytes)")
    if fw[APP_OFFSET:APP_OFFSET + 4] != bytes.fromhex("49480047"):  # both stock images start their app this way
        raise SystemExit(f"{path}: no app jump table at 0x10000; refusing")
    return fw[APP_OFFSET:]


def ask(dev, data: bytes, wait: float = 0.01, checksum: bool = True) -> bytes:
    dev.send_feature_report(msg(data, checksum))
    time.sleep(wait)
    return bytes(dev.get_feature_report(0, CHUNK + 1))[1:]  # drop report-id byte


def send_all(dev, pkts: list[bytes], gap: float, label: str) -> None:
    for i, p in enumerate(pkts):
        if dev.send_feature_report(p) < 0:
            raise SystemExit(f"{label}: write failed at chunk {i}/{len(pkts)}. Do not unplug; run `restore` again.")
        time.sleep(gap)
        if i % 200 == 0:
            print(f"\r{label}: {i * 100 // len(pkts)}%", end="", flush=True)
    print(f"\r{label}: 100%")


# ---------- screen ("oled") ----------

def oled_packets(app: bytes) -> tuple[bytes, list[bytes], bytes]:
    n = -(-len(app) // CHUNK)
    start = msg(bytes([0x31]) + n.to_bytes(2, "little"))
    check = msg(bytes([0xB1]) + sum(app).to_bytes(4, "little"))
    return start, chunks(app), check


def flash_oled(dev, path: Path) -> None:
    app = app_part(path)
    start, data, check = oled_packets(app)
    dev.send_feature_report(msg(bytes([0x30, 0x55, 0xAA, 0x55, 0xAA])))
    for _ in range(5):
        time.sleep(3)
        if ask(dev, bytes([0xB0]), 0.1)[:2] == bytes([0xB0, 1]):
            break
    else:
        raise SystemExit("screen did not enter its bootloader; nothing was written")
    dev.send_feature_report(start)
    time.sleep(0.01)
    send_all(dev, [msg(c, checksum=False) for c in data], 0.01, "screen")
    r = ask(dev, check[:5], wait=1.0)
    if r[1] != 0x55:
        raise SystemExit(f"screen checksum NOT confirmed ({r[:4].hex(' ')}). Run `restore --screen` again.")
    print("screen: verified OK")


# ---------- keyboard ("usb") ----------

def kb_packets(app: bytes) -> tuple[bytes, list[bytes], bytes]:
    n = -(-len(app) // CHUNK)
    start = msg(bytes([0xBA, 0xC0]) + n.to_bytes(2, "little") + len(app).to_bytes(4, "little"))
    check = msg(bytes([0xBA, 0xC2]) + n.to_bytes(2, "little") + sum(app).to_bytes(4, "little")
                + len(app).to_bytes(4, "little"), checksum=False)
    return start, chunks(app), check


def report_id(descriptor: bytes) -> int | None:
    """First Report ID (tag 0x85) in a HID report descriptor, walking short items properly."""
    i = 0
    while i < len(descriptor):
        prefix = descriptor[i]
        size = (0, 1, 2, 4)[prefix & 3]
        if prefix & 0xFC == 0x84 and size:
            return descriptor[i + 1]
        i += 1 + size
    return None


def open_boot():
    import hid

    for _ in range(10):
        for info in sorted(hid.enumerate(rt100.VID, BOOT_PID), key=lambda i: i["usage_page"] != 0xFF01):
            dev = hid.device()
            try:
                dev.open_path(info["path"])
                return rt100.HidDev(dev, report_id(bytes(dev.get_report_descriptor())) or 0)
            except OSError:
                dev.close()
        time.sleep(1)
    return None


def flash_keyboard(path: Path) -> None:
    app = app_part(path)
    start, data, check = kb_packets(app)
    boot = open_boot()  # already stuck in the bootloader?
    if boot is None:
        dev = rt100.open_device()
        dev.send_feature_report(msg(bytes([0x7F, 0x55, 0xAA, 0x55, 0xAA])))
        dev.close()
        time.sleep(1)
        boot = open_boot()
    if boot is None:
        raise SystemExit("keyboard bootloader (PID 0x4016) did not appear; nothing was written")
    try:
        for _ in range(10):
            if boot.send_feature_report(start) > 0:
                break
            time.sleep(1)
        else:
            raise SystemExit("bootloader refused the start message; nothing was written")
        send_all(boot, [msg(c, checksum=False) for c in data], 0.01, "keyboard")
        r = ask(boot, check, wait=0.1, checksum=False)
        if r[4] != 0x55:
            raise SystemExit(f"keyboard checksum NOT confirmed ({r[:8].hex(' ')}). Run `restore --keyboard` again.")
        print("keyboard: verified OK, it will restart")
    finally:
        boot.close()


FW_URL = "https://api2.rongyuan.tech:3816/download/fw_upgrade_file/1379_v108_oledv104"  # the driver's source


def fetch_official(zip_path: Path | None = None) -> None:
    """Get the stock images (not redistributed in this repo) and keep them only if the checksums match."""
    import io
    import urllib.request
    import zipfile

    if zip_path:
        data = zip_path.read_bytes()
    else:
        try:
            with urllib.request.urlopen(FW_URL, timeout=60) as r:
                data = r.read()
        except OSError as e:
            raise SystemExit(f"download failed ({e}).\nDownload {FW_URL} yourself (the server's certificate is "
                             "self-signed) and run: python rt100_flash.py fetch --zip FILE")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files = {name: z.read(name) for name in SHA256}
    for name, blob in files.items():
        if hashlib.sha256(blob).hexdigest() != SHA256[name]:
            raise SystemExit(f"{name}: unexpected checksum, not saved (Epomaker may have changed the file)")
    OFFICIAL.mkdir(parents=True, exist_ok=True)
    for name, blob in files.items():
        (OFFICIAL / name).write_bytes(blob)
    print(f"saved to {OFFICIAL}")


def verify_official() -> None:
    for name, want in SHA256.items():
        if not (OFFICIAL / name).exists():
            raise SystemExit(f"{name} missing: run `python rt100_flash.py fetch` first")
        got = hashlib.sha256((OFFICIAL / name).read_bytes()).hexdigest()
        if got != want:
            raise SystemExit(f"{name}: checksum mismatch, the backup is damaged. Re-download it.")
    print("official v108 / oledv104 images: checksums OK")


def versions() -> None:
    dev = rt100.open_device()
    kb = ask(dev, bytes([0x80]))
    scr = ask(dev, bytes([0xAD]))
    dev_id = ask(dev, bytes([0x8F]))
    dev.close()
    print(f"device id {int.from_bytes(dev_id[1:3], 'little')}, keyboard v{int.from_bytes(kb[1:3], 'little'):x}, "
          f"screen oledv{int.from_bytes(scr[1:3], 'little'):x}")


def main() -> None:
    ap = argparse.ArgumentParser(description="RT100 firmware flash / restore (official protocol)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info", help="show device id and firmware versions")
    p = sub.add_parser("fetch", help="get the official v108 / oledv104 images from Epomaker's server")
    p.add_argument("--zip", type=Path, help="use an already downloaded 1379_v108_oledv104 zip")
    sub.add_parser("verify", help="check the official backup files")
    p = sub.add_parser("restore", help="flash the official v108 / oledv104 images back")
    p.add_argument("--screen", action="store_true", help="only the screen chip")
    p.add_argument("--keyboard", action="store_true", help="only the keyboard chip")
    p = sub.add_parser("flash-screen", help="flash a (modified) screen image")
    p.add_argument("path", type=Path)
    a = ap.parse_args()

    if a.cmd == "info":
        versions()
    elif a.cmd == "fetch":
        fetch_official(a.zip)
    elif a.cmd == "verify":
        verify_official()
    elif a.cmd == "restore":
        verify_official()
        both = not (a.screen or a.keyboard)
        if a.screen or both:
            dev = rt100.open_device()
            try:
                flash_oled(dev, OFFICIAL / "firmwareOledFile.bin")
            finally:
                dev.close()
            if both:
                time.sleep(3)
        if a.keyboard or both:
            flash_keyboard(OFFICIAL / "firmwareFile.bin")
    elif a.cmd == "flash-screen":
        if input(f"Flash {a.path} to the SCREEN chip? Type YES: ") != "YES":
            sys.exit("aborted")
        dev = rt100.open_device()
        try:
            flash_oled(dev, a.path)
        finally:
            dev.close()


if __name__ == "__main__":
    main()
