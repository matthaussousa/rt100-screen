import pytest
from PIL import Image

import rt100
import rt100_flash

needs_fw = pytest.mark.skipif(not (rt100_flash.OFFICIAL / "firmwareOledFile.bin").exists(),
                              reason="stock firmware not present: python rt100_flash.py fetch")


def test_static_image_matches_sniffed_bytes():
    pkts = rt100.image_packets([rt100.to_rgb565(Image.new("RGB", (5, 5), "red"), 162, 173)])
    assert pkts[0][:12] == bytes.fromhex("a5000100f4da008b0000a2ad")  # sniffed init
    assert pkts[0][12:] == bytes(52)
    assert len(pkts) == 1002 and all(len(p) == 64 for p in pkts)
    assert pkts[1][:7] == bytes.fromhex("25000100000038")
    assert pkts[-1][:7] == bytes.fromhex("25000100e80334")  # seq 1000 LE, last chunk 52 bytes
    assert pkts[1][7] == rt100.checksum(pkts[1])
    assert pkts[1][8:10] == b"\xf8\x00"  # pure red in RGB565, high byte first


def test_slot_goes_in_byte_1():
    pkts = rt100.image_packets([bytes(162 * 173 * 2)], slot=3)
    assert pkts[0][1] == 3 and pkts[1][1] == 3 and pkts[0][7] == rt100.checksum(pkts[0])


def test_gif_uses_frame_index_and_count():
    frames = [bytes(162 * 173 * 2)] * 3
    pkts = rt100.image_packets(frames, delay_ms=100)
    assert pkts[0][:4] == bytes([0xA5, 0, 3, 100])
    assert len(pkts) == 1 + 3 * 1001
    assert pkts[1 + 1001 * 2][:4] == bytes([0x25, 2, 3, 100])  # third frame


def test_widget_packets():
    p = rt100.sysinfo_packet(cpu=42, cpu_temp=77, mem_used=4, mem_total=8, disk_free=99, disk_total=127)
    assert p[:22] == bytes.fromhex("22000000000000dd63007f0004000800") + bytes([42, 77, 0, 0, 0, 0])
    assert rt100.time_packet()[7] == 0xD7
    assert rt100.language_packet()[:8] == bytes.fromhex("2701000000000000")[:7] + bytes([0xFF - 0x28])


def test_transpose_matches_flip_then_rotate():
    img = Image.new("RGB", (3, 2))
    img.putdata([(i, 0, 0) for i in range(6)])
    t = img.transpose(Image.Transpose.FLIP_TOP_BOTTOM).transpose(Image.Transpose.ROTATE_270)  # 270 CCW = 90 CW
    assert t.tobytes() == img.transpose(Image.Transpose.TRANSPOSE).tobytes()


def test_gif_frames(tmp_path):
    p = tmp_path / "a.gif"
    frames = [Image.new("RGB", (200, 200), c) for c in ("red", "blue", "green")]
    frames[0].save(p, save_all=True, append_images=frames[1:], duration=100)
    fr, delay = rt100.gif_frames(str(p))
    assert (len(fr), delay) == (3, 100)


# ---------- rt100_flash (no hardware) ----------
import rt100_flash as fl


@needs_fw
def test_official_images_intact():
    fl.verify_official()


def test_report_id_parser():
    assert fl.report_id(bytes.fromhex("06ffff0902a1010902158025 7f954075 08b102c0".replace(" ", ""))) is None
    assert fl.report_id(bytes.fromhex("050c0901a1018503")) == 3
    assert fl.report_id(bytes.fromhex("0601ff0901a1018501")) == 1
    assert fl.report_id(bytes.fromhex("26853c")) is None  # 0x85 inside a 2-byte value is not a tag


@needs_fw
def test_keyboard_packets_match_driver():
    app = fl.app_part(fl.OFFICIAL / "firmwareFile.bin")
    start, data, check = fl.kb_packets(app)
    n = len(data)
    assert n == -(-len(app) // 64) and all(len(c) == 64 for c in data)
    assert start[:7] == bytes([0xBA, 0xC0]) + n.to_bytes(2, "little") + len(app).to_bytes(4, "little")[:3]
    assert start[7] == fl.rt100.checksum(start)
    assert check[:12] == bytes([0xBA, 0xC2]) + n.to_bytes(2, "little") + sum(app).to_bytes(4, "little") + len(app).to_bytes(4, "little")
    assert b"".join(data)[:len(app)] == app


@needs_fw
def test_screen_packets_match_driver():
    app = fl.app_part(fl.OFFICIAL / "firmwareOledFile.bin")
    start, data, check = fl.oled_packets(app)
    assert start[:3] == bytes([0x31]) + len(data).to_bytes(2, "little")
    assert check[:5] == bytes([0xB1]) + sum(app).to_bytes(4, "little")
    assert start[7] == fl.rt100.checksum(start) and check[7] == fl.rt100.checksum(check)


def test_rejects_non_firmware(tmp_path):
    import pytest
    bad = tmp_path / "x.bin"
    bad.write_bytes(bytes(0x20000))
    with pytest.raises(SystemExit):
        fl.app_part(bad)


def test_hiddev_never_lets_hidapi_eat_a_leading_zero():
    sent = []

    class Fake:
        def send_feature_report(self, b):
            sent.append(bytes(b))
            return len(b)

    rt100.HidDev(Fake()).send_feature_report(bytes(64))  # firmware chunk starting with 00
    assert sent[0] == bytes(65) and len(sent[0]) == 65


# ---------- rt100_patch (no hardware) ----------
import rt100_patch as pt


@needs_fw
def test_glyph_codec_roundtrips_official_font():
    fw = (fl.OFFICIAL / "firmwareOledFile.bin").read_bytes()
    for i in range(len(pt.GLYPHS)):
        raw = fw[pt.FONT16X32 + i * 64:pt.FONT16X32 + (i + 1) * 64]
        assert pt.encode(pt.decode(raw, 16, 32), 16, 32) == raw


@needs_fw
def test_heart_patch_only_touches_percent_glyph():
    src = (fl.OFFICIAL / "firmwareOledFile.bin").read_bytes()
    fw = bytearray(src)
    pt.replace_glyph(fw, "%", pt.heart())
    diff = [i for i, (x, y) in enumerate(zip(fw, src)) if x != y]
    pct = pt.FONT16X32 + 11 * 64
    assert diff and all(pct <= i < pct + 64 for i in diff)


def test_badge_parsing_and_dashboard_render():
    sample = '"LSDisplayName"="Mail" ASN:0x0-0x1234:\n    "StatusLabel"={ "label"="3" }\n'
    assert rt100.parse_badge(sample) == ("Mail", "3")
    assert rt100.parse_badge('"LSDisplayName"="Finder" ASN:0x0-0x14014:\n') is None
    img = rt100.draw_dashboard(badges=[("Mail", "3"), ("Slack", "•")])
    assert img.size == (rt100.W, rt100.H)


@needs_fw
def test_battery_patch_touches_only_cave_and_two_calls():
    src = (fl.OFFICIAL / "firmwareOledFile.bin").read_bytes()
    fw = bytearray(src)
    pt.battery_patch(fw)
    diff = {i for i, (x, y) in enumerate(zip(fw, src)) if x != y}
    allowed = set(range(pt.CAVE, pt.CAVE + 192)) | set(range(pt.BATTERY_LAST_FILL, pt.BATTERY_LAST_FILL + 4)) \
        | set(range(pt.WEEKDAY_DRAW, pt.WEEKDAY_DRAW + 4))
    assert diff and diff <= allowed
    assert fw[pt.BATTERY_LAST_FILL:pt.BATTERY_LAST_FILL + 4] == pt._bl(pt.BATTERY_LAST_FILL, pt.CAVE)
    # emulated in Unicorn during development: draws '  5%', ' 57%', '100%' at (104,5) and forwards the fill
    assert pt.battery_hook(pt.CAVE).hex().startswith("30b585b0002400940")


@needs_fw
def test_bl_encoding_matches_firmware():
    fw = (fl.OFFICIAL / "firmwareOledFile.bin").read_bytes()
    assert fw[pt.BATTERY_LAST_FILL:pt.BATTERY_LAST_FILL + 4] == pt._bl(pt.BATTERY_LAST_FILL, pt.FILL_RECT)
    assert fw[pt.WEEKDAY_DRAW:pt.WEEKDAY_DRAW + 4] == pt._bl(pt.WEEKDAY_DRAW, 0x107CC)


def test_temp_packet_goes_to_weather_slot_in_celsius():
    p = rt100.temp_packet(44)
    assert p[:9] == bytes.fromhex("2a000000000000d5") + bytes([44]) and p[14] == 0  # unit 0 = °C
    assert rt100.temp_packet(-5)[8] == 0xFB  # signed byte


@needs_fw
def test_date_patch_reorders_to_ddmmyyyy():
    src = (fl.OFFICIAL / "firmwareOledFile.bin").read_bytes()
    fw = bytearray(src)
    pt.date_ddmmyyyy_patch(fw)
    assert sorted(i for i, (x, y) in enumerate(zip(fw, src)) if x != y) == sorted(pt.DATE_X)
    xs = sorted(new for _, new in pt.DATE_X.values())
    assert xs == list(range(10, 137, 14))  # ten 14-px cells, no overlap, ends before the side bar (x=162)


@needs_fw
def test_centered_layout_only_moves_coordinates():
    src = (fl.OFFICIAL / "firmwareOledFile.bin").read_bytes()
    fw = bytearray(src)
    pt.battery_patch(fw, *pt.POSITIONS["battery_text"])
    pt.date_ddmmyyyy_patch(fw)
    before = bytes(fw)
    pt.layout_patch(fw)
    sites = {o for _, xs, ys in pt.LAYOUT.values() for o in xs + ys}
    nops = {o + k for o in pt.LAYOUT_NOPS + [pt.RAM_SLOT] for k in range(4)}
    ram = set(range(pt.DEAD_PHOTO, 0x1102A))
    assert {i for i, (x, y) in enumerate(zip(fw, before)) if x != y} <= sites | nops | ram
    entry = pt.ram_hook(pt.DEAD_PHOTO, pt.POSITIONS)[1]
    assert fw[pt.RAM_SLOT:pt.RAM_SLOT + 4] == pt._bl(pt.RAM_SLOT, pt.DEAD_PHOTO + entry)
    assert len(sites) == sum(len(xs) + len(ys) for _, xs, ys in pt.LAYOUT.values())  # no site listed twice
    # rendered with tools/preview_screen.py during development: clock, date, battery, USB, TEMP | CPU centred


def test_ram_packet_codes_ram_in_cpu_byte():
    base = rt100.sysinfo_packet(18, 44)
    p = rt100.ram_packet(base, 63.4)
    assert p[16] == 128 + 63 and p[:16] == base[:16] and p[17:] == base[17:]
    assert rt100.ram_packet(base, 100)[16] == 128 + 99
