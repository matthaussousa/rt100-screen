"""Drive the Epomaker RT100 mini screen over USB HID.

Protocol read from the official EPOMAKER Driver v4 app (dist/js/7b0fe1d1.js, device "yc3121_cy_rt100_soc"),
first found in github.com/strodgers/epomaker-controller (MIT).
64-byte feature reports, checksum at byte 7 = 0xFF - sum(bytes[0:7]).
"""
import argparse
import datetime
import shutil
import signal
import subprocess
import time

from PIL import Image, ImageDraw, ImageFont

VID = 0x3151
PIDS = (0x4010, 0x4015, 0x5002)  # wired only; 2.4G dongle needs an extra init we skip
W, H = 162, 173
REPORT = 64
PAYLOAD = REPORT - 8
MAX_FRAMES = 56


def checksum(head: bytes) -> int:
    return (0xFF - sum(head[:7])) & 0xFF


def packet(head7: bytes, data: bytes = b"") -> bytes:
    """7 header bytes + checksum + data, zero-padded to 64."""
    buf = bytes(head7) + bytes([checksum(head7)]) + data
    assert len(buf) <= REPORT, len(buf)
    return buf.ljust(REPORT, b"\0")


def to_rgb565(img: Image.Image, w: int, h: int) -> bytes:
    """Resize to w x h, then transpose (= the firmware's flip-vertical + rotate-90-CW), RGB565 big-endian."""
    img = img.convert("RGB").resize((w, h)).transpose(Image.Transpose.TRANSPOSE)
    out = bytearray()
    raw = img.tobytes()
    for i in range(0, len(raw), 3):
        r, g, b = raw[i:i + 3]
        v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
        out += v.to_bytes(2, "big")
    return bytes(out)


def image_packets(frames: list[bytes], slot: int = 0, delay_ms: int = 0) -> list[bytes]:
    """Init report (0xA5) then 0x25 data reports, as the official Epomaker Driver v4 sends them.

    Init:  a5 cur n delay len16LE 00 cs | left top right bottom (lo) | (hi) x4 | len>>16 len>>24
    Data:  25 cur n delay seq16LE chunk_len cs | 56 bytes RGB565
    cur = image slot for a still image, frame index for a GIF. The rect is always the full 162x173 area.
    """
    n, size = len(frames), W * H * 2
    head = bytes([0xA5, slot if n == 1 else 0, n, min(delay_ms, 255)]) + size.to_bytes(2, "little") + b"\0"
    rect = bytes([0, 0, W & 0xFF, H & 0xFF, 0, 0, W >> 8, H >> 8, (size >> 16) & 0xFF, size >> 24])
    pkts = [packet(head, rect)]
    for i, data in enumerate(frames):
        cur = slot if n == 1 else i
        for seq in range(0, size, PAYLOAD):
            chunk = data[seq:seq + PAYLOAD]
            hdr = bytes([0x25, cur, n, min(delay_ms, 255)]) + (seq // PAYLOAD).to_bytes(2, "little") + bytes([len(chunk)])
            pkts.append(packet(hdr, chunk))
    return pkts


def gif_frames(path: str) -> tuple[list[Image.Image], int]:
    """Composited RGB frames (max 56) and per-frame delay."""
    src = Image.open(path)
    n_all = getattr(src, "n_frames", 1)
    n = min(n_all, MAX_FRAMES)
    step = n_all / n
    canvas = Image.new("RGBA", src.size, (0, 0, 0, 255))
    frames = []
    for i in range(n):
        src.seek(int(i * step))
        canvas.alpha_composite(src.convert("RGBA"))
        frames.append(canvas.convert("RGB"))
        if getattr(src, "disposal_method", 0) == 2:
            canvas = Image.new("RGBA", src.size, (0, 0, 0, 255))
    return frames, int(src.info.get("duration", 66) * step)


def simple_packet(cmd: int, data: bytes = b"") -> bytes:
    return packet(bytes([cmd, 0, 0, 0, 0, 0, 0]), data)


def sysinfo_packet(cpu: int, cpu_temp: int, mem_used: int = 0, mem_total: int = 0, disk_free: int = 0,
                   disk_total: int = 0, net_up: int = 0, net_down: int = 0) -> bytes:
    """0x22 SET_OLEDOPTION: sizes in GB as LE16, cpu % and temp as single bytes."""
    le = lambda v: max(0, min(0xFFFF, v)).to_bytes(2, "little")
    clamp = lambda v: max(0, min(255, v))
    return simple_packet(0x22, le(disk_free) + le(disk_total) + le(mem_used) + le(mem_total)
                         + bytes([clamp(cpu), clamp(cpu_temp)]) + le(net_up) + le(net_down))


def temp_packet(celsius: int) -> bytes:
    """0x2A SET_OLEDWEATHER: the side bar's TEMP slot shows this value (byte 14: 0 = °C, 1 = °F)."""
    return simple_packet(0x2A, bytes([celsius & 0xFF, 0, 0, 0, 0, 0, 0]))  # & 0xFF: firmware reads it signed


def language_packet() -> bytes:
    """0x27: the driver always sends 1; it toggles the screen between Chinese and English."""
    return packet(bytes([0x27, 1, 0, 0, 0, 0, 0]))


def time_packet(t: datetime.datetime | None = None) -> bytes:
    t = t or datetime.datetime.now()
    return simple_packet(0x28, t.year.to_bytes(2, "big") + bytes([t.month, t.day, t.hour, t.minute, t.second]))


# ---------- device ----------

class HidDev:
    """Always sends the report-id byte explicitly. hidapi treats byte 0 as the report id and drops it
    when it is 0x00, which silently shortened any packet starting with 00 (e.g. firmware chunks)."""

    def __init__(self, dev, rid: int = 0):
        self.dev, self.rid = dev, rid

    def send_feature_report(self, pkt: bytes) -> int:
        return self.dev.send_feature_report(bytes([self.rid]) + bytes(pkt))

    def get_feature_report(self, rid: int, n: int):
        return self.dev.get_feature_report(self.rid, n)

    def close(self):
        self.dev.close()


def open_device():
    import hid  # imported here so the offline tests don't need hidapi

    tried = []
    # Interface 2 (page 0xFFFF, usage 2) declares the 64-byte feature report; the firmware tolerates others, but be exact.
    for info in sorted(hid.enumerate(VID, 0), key=lambda i: (i["usage_page"], i["usage"]) != (0xFFFF, 2)):
        if info["product_id"] not in PIDS:
            continue
        dev = HidDev(hid.device())
        try:
            dev.dev.open_path(info["path"])
            # Probe: a time report is harmless and tells us this interface takes feature reports.
            if dev.send_feature_report(time_packet()) > 0:
                return dev
        except OSError as e:
            tried.append(f"{info['path']!r}: {e}")
        dev.close()
    raise SystemExit("RT100 not found over USB (wired). Quit the Epomaker driver and check the cable.\n"
                     + "\n".join(tried))


def send(dev, pkts: list[bytes], gap: float = 0.001) -> None:
    """Send reports; Ctrl+C is held off until the upload ends, since a half upload can freeze the keyboard."""
    old = signal.signal(signal.SIGINT, signal.SIG_IGN) if len(pkts) > 1 else None
    try:
        for i, p in enumerate(pkts):
            if dev.send_feature_report(p) < 0:
                raise OSError(f"write failed at report {i}/{len(pkts)}")
            time.sleep(gap)  # the screen hangs if reports arrive too fast
    finally:
        if old is not None:
            signal.signal(signal.SIGINT, old)


def mac_cpu_temp() -> int | None:
    """psutil has no sensors on macOS. macmon reads Apple Silicon; osx-cpu-temp only Intel (it says 0.0 on M-series)."""
    import json

    if exe := shutil.which("macmon"):
        out = subprocess.run([exe, "pipe", "-s", "1", "-i", "500"], capture_output=True, text=True).stdout
        try:
            return round(json.loads(out.splitlines()[0])["temp"]["cpu_temp_avg"]) or None
        except (IndexError, KeyError, TypeError, ValueError):
            pass
    if exe := shutil.which("osx-cpu-temp"):
        out = subprocess.run([exe], capture_output=True, text=True).stdout
        try:
            return round(float(out.split("°")[0])) or None
        except ValueError:
            return None
    return None


# ---------- dashboard ----------

def parse_badge(lsappinfo_out: str) -> tuple[str, str] | None:
    """('Mail', '3') from `lsappinfo info -only name -only StatusLabel` output, None if no badge."""
    import re

    label = re.search(r'"label"="([^"]+)"', lsappinfo_out)
    name = re.search(r'"(?:LSDisplayName|name)"="([^"]+)"', lsappinfo_out)
    return (name.group(1) if name else "?", label.group(1)) if label else None


def dock_badges() -> list[tuple[str, str]]:
    """Unread badges on Dock icons: the only per-app 'unseen' count macOS exposes without special access."""
    import re

    asns = re.findall(r"ASN:(0x[0-9a-f]+-0x[0-9a-f]+)", subprocess.run(
        ["lsappinfo", "list"], capture_output=True, text=True).stdout)
    out = []
    for asn in asns:
        info = subprocess.run(["lsappinfo", "info", "-only", "name", "-only", "StatusLabel", asn],
                              capture_output=True, text=True).stdout
        if (b := parse_badge(info)) is not None:
            out.append(b)
    return out


def draw_dashboard(badges: list[tuple[str, str]] | None = None) -> Image.Image:
    """Edit this to change what the dashboard shows. Time, battery, connection, CPU and temp
    are drawn by the keyboard itself around this 162x173 area."""
    import psutil

    img = Image.new("RGB", (W, H), "black")
    d = ImageDraw.Draw(img)
    f22, f14, f12 = ImageFont.load_default(22), ImageFont.load_default(14), ImageFont.load_default(12)
    now = datetime.datetime.now()
    d.text((W // 2, 16), now.strftime("%d/%m/%Y"), font=f22, fill="white", anchor="mm")

    mem = psutil.virtual_memory()
    gb = 1024 ** 3
    for i, (label, pct, text, color) in enumerate([
        ("CPU", psutil.cpu_percent(), f"{psutil.cpu_percent():.0f}%", "#4ade80"),
        ("RAM", mem.percent, f"{(mem.total - mem.available) / gb:.1f}/{mem.total / gb:.0f} GB", "#60a5fa"),
    ]):
        y = 38 + i * 34
        d.text((8, y), label, font=f14, fill="#aaa")
        d.text((W - 8, y), text, font=f14, fill="white", anchor="ra")
        d.rectangle((8, y + 18, W - 8, y + 25), outline="#444")
        d.rectangle((8, y + 18, 8 + (W - 16) * pct / 100, y + 25), fill=color)

    badges = dock_badges() if badges is None else badges
    total = sum(int(n) if n.isdigit() else 1 for _, n in badges)  # non-numeric badges ("•") count as 1
    d.text((8, 108), "NOTIFICATIONS", font=f12, fill="#aaa")
    d.text((W - 8, 104), str(total), font=f22, fill="#f87171" if total else "white", anchor="ra")
    for i, (app, n) in enumerate(badges[:3]):
        d.text((8, 130 + i * 14), f"{app[:16]}", font=f12, fill="white")
        d.text((W - 8, 130 + i * 14), n if n.isdigit() else "new", font=f12, fill="#f87171", anchor="ra")
    return img


# ---------- CLI ----------

def system_info(cpu_temp: int | None = None, cpu: int | None = None) -> list[bytes]:
    """Side bar feed: CPU % (system-info packet) and CPU temperature (shown through the weather slot)."""
    import psutil

    gb = lambda b: round(b / 1024 ** 3)
    mem, disk, net = psutil.virtual_memory(), psutil.disk_usage("/"), psutil.net_io_counters()
    temp = cpu_temp if cpu_temp is not None else mac_cpu_temp()
    pkts = [sysinfo_packet(round(psutil.cpu_percent()) if cpu is None else cpu, temp or 0, gb(mem.used), gb(mem.total),
                          gb(disk.free), gb(disk.total), gb(net.bytes_sent), gb(net.bytes_recv))]
    if temp is not None:  # no reading: leave the last value instead of showing 0
        pkts.append(temp_packet(temp))
    return pkts


def ram_packet(sysinfo_pkt: bytes, percent: float) -> bytes:
    """Same sysinfo packet with RAM % in the CPU byte as 128 + value (the patched screen firmware splits them)."""
    p = bytearray(sysinfo_pkt)
    p[16] = 128 + min(99, round(percent))  # checksum covers bytes 0-6 only
    return bytes(p)


def main() -> None:
    ap = argparse.ArgumentParser(description="Epomaker RT100 screen tool")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("image")
    p.add_argument("path")
    p.add_argument("--slot", type=int, default=0, help="image slot (the driver's 'layer')")
    sub.add_parser("gif").add_argument("path")
    p = sub.add_parser("sysinfo", help="send CPU/RAM/disk/network to the built-in side bar")
    p.add_argument("--cpu", type=int, help="override CPU %%")
    p.add_argument("--temp", type=int, help="override CPU temperature")
    sub.add_parser("time")
    sub.add_parser("language", help="toggle the screen between Chinese and English")
    p = sub.add_parser("dashboard", help="render draw_dashboard() and push it every N seconds")
    p.add_argument("--interval", type=float, default=10)
    p = sub.add_parser("daemon", help="keep the built-in clock and side bar fed")
    p.add_argument("--interval", type=float, default=3)
    a = ap.parse_args()

    import psutil

    psutil.cpu_percent()  # first call always returns 0; prime it
    dev = open_device()
    try:
        if a.cmd == "image":
            send(dev, image_packets([to_rgb565(Image.open(a.path), W, H)], slot=a.slot))
        elif a.cmd == "gif":
            frames, delay = gif_frames(a.path)
            print(f"{len(frames)} frames, {delay} ms (device max 255)")
            send(dev, image_packets([to_rgb565(f, W, H) for f in frames], delay_ms=delay))
        elif a.cmd == "sysinfo":
            time.sleep(0.5)
            send(dev, system_info(a.temp, a.cpu))
        elif a.cmd == "time":
            send(dev, [time_packet()])
        elif a.cmd == "language":
            send(dev, [language_packet()])
        elif a.cmd == "dashboard":
            send(dev, [time_packet()])
            while True:  # also feeds the keyboard's own side bar so one process does everything
                send(dev, system_info())
                send(dev, image_packets([to_rgb565(draw_dashboard(), W, H)]))
                time.sleep(a.interval)
        elif a.cmd == "daemon":
            import psutil

            send(dev, [time_packet()])
            while True:
                pkts = system_info()
                send(dev, pkts)
                time.sleep(1)  # let the keyboard forward CPU before RAM replaces it
                send(dev, [ram_packet(pkts[0], psutil.virtual_memory().percent)])
                time.sleep(a.interval)
    except KeyboardInterrupt:
        pass
    finally:
        dev.close()


if __name__ == "__main__":
    main()
