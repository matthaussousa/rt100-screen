"""Build a modified RT100 screen firmware (oledv104) from the official image.

Findings (see RESTORE.md for the recovery path):
- file offset X is loaded at 0x01000200 + X (checked against the reset/default handlers); the program
  starts at file 0x10000. Branches below are computed in file offsets, which is equivalent.
- the screen is 240x240: header 240x67, image area 162x173 at (0,67), side bar x=163..239.
- glyphs are 1-bit, stored column by column: each column is ceil(h/8) bytes, top pixel = bit 7.
- the 16x32 font used by the clock and the side bar starts at 0x174E3: '0'..'9', ':', '%'.
"""
import argparse
import hashlib
from pathlib import Path

from PIL import Image

import rt100_flash

FONT16X32 = 0x174E3
GLYPHS = "0123456789:%"
OUT = Path(__file__).parent / "firmware-custom"


def encode(img: Image.Image, w: int, h: int) -> bytes:
    """Image -> firmware bitmap (lit pixel = bright)."""
    img = img.convert("L").resize((w, h))
    out = bytearray()
    for x in range(w):
        for k in range(-(-h // 8)):
            v = 0
            for bit in range(8):
                y = k * 8 + bit
                if y < h and img.getpixel((x, y)) >= 128:
                    v |= 0x80 >> bit
            out.append(v)
    return bytes(out)


def decode(data: bytes, w: int, h: int) -> Image.Image:
    img = Image.new("L", (w, h))
    bpc = -(-h // 8)
    for x in range(w):
        for k in range(bpc):
            for bit in range(8):
                y = k * 8 + bit
                if y < h and data[x * bpc + k] & (0x80 >> bit):
                    img.putpixel((x, y), 255)
    return img


def replace_glyph(fw: bytearray, char: str, img: Image.Image) -> None:
    off = FONT16X32 + GLYPHS.index(char) * 64
    fw[off:off + 64] = encode(img, 16, 32)


# ---------- battery % in the header (replaces the weekday name) ----------
# File offsets (address = 0x01000200 + offset):
FILL_RECT = 0x1050C      # fill_rect(x, y, w, h, [sp]=colour)
DRAW_STRING = 0x10A84    # draw_string(x, y, cw, ch, [sp]=colour, [sp+4]=text, [sp+8]=font)
BATTERY_LAST_FILL = 0x111F2  # last `bl fill_rect` of the battery-icon routine, runs every main-loop pass
WEEKDAY_DRAW = 0x114FA   # `bl draw_bitmap` that draws the weekday name at (100,16) 72x16
CAVE = 0x10140           # 192 zero bytes before the reset handler; nothing points into it
BATTERY_LEVEL = 0x20061  # RAM byte 0..100 (struct 0x2004C + 0x15, read by the battery routine)
FONT14X28 = 0x0101621B   # ASCII font pointer, as the firmware passes it to draw_string


def _bl(at: int, target: int) -> bytes:
    off = target - (at + 4)
    assert -(1 << 22) <= off < (1 << 22) and off % 2 == 0
    return ((0xF000 | ((off >> 12) & 0x7FF)).to_bytes(2, "little")
            + (0xF800 | ((off >> 1) & 0x7FF)).to_bytes(2, "little"))


def battery_hook(at: int, x: int = 104, y: int = 5) -> bytes:
    """Thumb-1 code: redo the hooked fill_rect, then draw ' 87%' (on battery), ' CHG' (charging) or
    '100%' (full). The keyboard reports level 0 while charging, so no percentage exists then."""
    h = lambda v: v.to_bytes(2, "little")
    code = bytearray()
    labels, fixups = {}, []

    def op(v): code.extend(h(v))
    def b_to(cond, label):  # cond None = unconditional
        fixups.append((len(code), cond, label)); op(0)
    def bl(target): code.extend(_bl(at + len(code), target))
    def mark(label): labels[label] = len(code)

    op(0xB530)                 # push {r4, r5, lr}
    op(0xB085)                 # sub sp, #20
    op(0x2400)                 # movs r4, #0          ; colour black, as the original call used
    op(0x9400)                 # str r4, [sp]
    bl(FILL_RECT)              # the fill we replaced (r0-r3 untouched so far)
    op(0x466D)                 # mov r5, sp
    op(0x4800 | 0 << 8)        # ldr r0, [pc, #lit_level]  (patched below)
    lit_level_at = len(code) - 2
    op(0x7804)                 # ldrb r4, [r0]        ; level, only real when running on battery
    op(0x78C1)                 # ldrb r1, [r0, #3]    ; charge state: 1 charging, 2 full
    op(0x2901); b_to(1, "nc")  # cmp r1, #1 ; bne nc
    op(0x4A00)                 # ldr r2, [pc, #lit_chg]  (patched below)
    lit_chg_at = len(code) - 2
    op(0x9203)                 # str r2, [sp, #12]    ; " CHG"
    b_to(None, "fin")
    mark("nc")
    op(0x2902); b_to(1, "lvl")  # cmp r1, #2 ; bne lvl
    op(0x2464)                 # movs r4, #100
    mark("lvl")
    op(0x2C64); b_to(9, "ok")  # cmp r4, #100 ; bls ok
    op(0x2464)                 # movs r4, #100
    mark("ok")
    op(0x2220)                 # movs r2, #' '
    op(0x2C64); b_to(3, "h")   # cmp r4, #100 ; blo h
    op(0x2231)                 # movs r2, #'1'
    op(0x3C64)                 # subs r4, #100
    mark("h")
    op(0x732A)                 # strb r2, [r5, #12]
    op(0x2300)                 # movs r3, #0
    mark("t")
    op(0x2C0A); b_to(3, "td")  # cmp r4, #10 ; blo td
    op(0x3C0A)                 # subs r4, #10
    op(0x3301)                 # adds r3, #1
    b_to(None, "t")
    mark("td")
    op(0x3330)                 # adds r3, #'0'
    op(0x2A31); b_to(0, "ts")  # cmp r2, #'1' ; beq ts
    op(0x2B30); b_to(1, "ts")  # cmp r3, #'0' ; bne ts
    op(0x2320)                 # movs r3, #' '
    mark("ts")
    op(0x736B)                 # strb r3, [r5, #13]
    op(0x3430)                 # adds r4, #'0'
    op(0x73AC)                 # strb r4, [r5, #14]
    op(0x2025)                 # movs r0, #'%'
    op(0x73E8)                 # strb r0, [r5, #15]
    mark("fin")
    op(0x2000)                 # movs r0, #0
    op(0x7428)                 # strb r0, [r5, #16]
    op(0x43C0)                 # mvns r0, r0          ; white
    op(0x9000)                 # str r0, [sp]
    op(0xA803)                 # add r0, sp, #12
    op(0x9001)                 # str r0, [sp, #4]
    op(0x4800)                 # ldr r0, [pc, #lit_font]  (patched below)
    lit_font_at = len(code) - 2
    op(0x9002)                 # str r0, [sp, #8]
    op(0x2000 | x)             # movs r0, #x
    op(0x2100 | y)             # movs r1, #y
    op(0x220E)                 # movs r2, #14
    op(0x231C)                 # movs r3, #28
    bl(DRAW_STRING)
    op(0xB005)                 # add sp, #20
    op(0xBD30)                 # pop {r4, r5, pc}
    if (at + len(code)) % 4:
        op(0xBF00)             # nop, align the literal pool
    lits = {"level": len(code)}
    code += BATTERY_LEVEL.to_bytes(4, "little")
    lits["font"] = len(code)
    code += FONT14X28.to_bytes(4, "little")
    lits["chg"] = len(code)
    code += b" CHG"

    for pos, lit in ((lit_level_at, "level"), (lit_font_at, "font"), (lit_chg_at, "chg")):
        imm = lits[lit] - ((at + pos + 4) & ~3) + at
        assert imm % 4 == 0 and 0 <= imm < 1024
        code[pos:pos + 2] = h(0x4800 | (code[pos + 1] & 7) << 8 | imm // 4)
    for pos, cond, label in fixups:
        off = labels[label] - (pos + 4)
        assert off % 2 == 0
        if cond is None:
            assert -2048 <= off < 2048
            code[pos:pos + 2] = h(0xE000 | ((off >> 1) & 0x7FF))
        else:
            assert -256 <= off < 256
            code[pos:pos + 2] = h(0xD000 | cond << 8 | ((off >> 1) & 0xFF))
    return bytes(code)


def battery_patch(fw: bytearray, x: int = 104, y: int = 5) -> None:
    hook = battery_hook(CAVE, x, y)
    assert len(hook) <= 192 and fw[CAVE:CAVE + len(hook)] == bytes(len(hook)), "cave not free"
    assert fw[BATTERY_LAST_FILL:BATTERY_LAST_FILL + 4] == _bl(BATTERY_LAST_FILL, FILL_RECT), "unexpected code"
    assert fw[WEEKDAY_DRAW:WEEKDAY_DRAW + 4] == _bl(WEEKDAY_DRAW, 0x107CC), "unexpected code"
    fw[CAVE:CAVE + len(hook)] = hook
    fw[BATTERY_LAST_FILL:BATTERY_LAST_FILL + 4] = _bl(BATTERY_LAST_FILL, CAVE)
    fw[WEEKDAY_DRAW:WEEKDAY_DRAW + 4] = bytes.fromhex("00bf00bf")  # nop; nop


# ---------- RAM % next to CPU (centred layout) ----------
DRAW_BITMAP = 0x107CC
DEAD_PHOTO = 0x10CB0     # photo/GIF routines 0x10CAE..0x110CA: only caller is the main-loop call we remove
RAM_SLOT = 0x102E4       # that main-loop call; becomes `bl ram_hook`
DIGITS16X32 = 0x010176E3  # '0'..'9', ':', '%' (64 bytes each), as the firmware passes it
SCREEN_ON = 0x2A0CC      # +0x1D: the draw routines return early when this is 0
REAL = 0x01000200        # address of file offset 0
CPU_BYTE = 0x2A0EF       # CPU % as the keyboard forwards it (0x2A0EC + 3)
SHADOW = 0x2E000         # 2 spare bytes (last CPU, last RAM): above all .bss (ends ~0x2BBAC), far below SP 0x30000


class _Asm:
    """Just enough Thumb-1 for the hooks: 16-bit ops, bl, branches to labels, ldr from a literal pool."""

    def __init__(self, at):
        self.at, self.code, self.labels, self.fix, self.lits = at, bytearray(), {}, [], []

    def op(self, *vs):
        for v in vs:
            self.code += v.to_bytes(2, "little")

    def bl(self, target):
        self.code += _bl(self.at + len(self.code), target)

    def b(self, cond, label):  # cond None = always
        self.fix.append((len(self.code), cond, label)); self.op(0)

    def mark(self, label):
        self.labels[label] = len(self.code)

    def ldr(self, rd, value):
        self.lits.append((len(self.code), rd, value)); self.op(0)

    def finish(self, data=b""):
        """Append the literal pool, then data (its address is DATA, usable as an ldr value)."""
        if (self.at + len(self.code)) % 4:
            self.op(0xBF00)
        pool = {}
        for _, _, v in self.lits:
            if v != "DATA" and v not in pool:
                pool[v] = len(self.code); self.code += v.to_bytes(4, "little")
        if data:
            pool["DATA"] = len(self.code)
            self.code += data
        for pos, rd, v in self.lits:
            if v == "DATA":
                v = REAL + self.at + pool["DATA"]
                if v not in pool:
                    pool[v] = len(self.code); self.code += v.to_bytes(4, "little")
            imm = pool[v] - ((pos + 4) & ~3) if (self.at % 4 == 0) else None
            assert imm is not None and imm % 4 == 0 and 0 <= imm < 1024
            self.code[pos:pos + 2] = (0x4800 | rd << 8 | imm // 4).to_bytes(2, "little")
        for pos, cond, label in self.fix:
            off = self.labels[label] - (pos + 4)
            assert off % 2 == 0 and (-2048 <= off < 2048 if cond is None else -256 <= off < 256)
            v = 0xE000 | (off >> 1) & 0x7FF if cond is None else 0xD000 | cond << 8 | (off >> 1) & 0xFF
            self.code[pos:pos + 2] = v.to_bytes(2, "little")
        return bytes(self.code)


def ram_hook(at: int, pos: dict) -> tuple[bytes, int]:
    """CPU and RAM share the CPU byte: the Mac sends CPU % as 0..100 and RAM % as 128 + value.
    Keeps the last of each in spare RAM and draws both (16x32 digits). Returns (code, entry offset)."""
    a = _Asm(at)
    # draw_pct(r0 = value, r1 = x, r2 = y): 2 digits + '%', tens hidden below 10, capped at 99
    a.op(0xB5F0, 0xB083, 0x1C04, 0x1C0E, 0x1C17)  # push {r4-r7, lr}; sub sp, #12; mov r4, r0; r6 = x; r7 = y
    a.op(0x2C63); a.b(9, "ok"); a.op(0x2463)    # cmp r4, #99; bls ok; movs r4, #99
    a.mark("ok")
    a.op(0x2000, 0x43C5, 0x2300)                # movs r0, #0; mvns r5, r0 (white); movs r3, #0
    a.mark("t")
    a.op(0x2C0A); a.b(3, "td")                  # cmp r4, #10; blo td
    a.op(0x3C0A, 0x3301); a.b(None, "t")        # subs r4, #10; adds r3, #1; b t
    a.mark("td")
    a.op(0x9500, 0x2B00); a.b(1, "vis")         # str r5, [sp]; cmp r3, #0; bne vis
    a.op(0x2000, 0x9000)                        # movs r0, #0; str r0, [sp]   ; black = hidden
    a.mark("vis")
    a.ldr(1, DIGITS16X32)
    a.op(0x0198, 0x1840, 0x9001)                # lsls r0, r3, #6; adds r0, r0, r1; str r0, [sp, #4]
    a.op(0x1C30, 0x1C39, 0x2210, 0x2320); a.bl(DRAW_BITMAP)        # mov r0, r6; mov r1, r7
    a.op(0x9500); a.ldr(1, DIGITS16X32)
    a.op(0x01A0, 0x1840, 0x9001)                # lsls r0, r4, #6; adds r0, r0, r1; str r0, [sp, #4]
    a.op(0x1C30, 0x3010, 0x1C39, 0x2210, 0x2320); a.bl(DRAW_BITMAP)  # x + 16
    a.op(0x9500); a.ldr(0, DIGITS16X32 + 11 * 64); a.op(0x9001)        # '%'
    a.op(0x1C30, 0x3020, 0x1C39, 0x2210, 0x2320); a.bl(DRAW_BITMAP)  # x + 32
    a.op(0xB003, 0xBDF0)                        # add sp, #12; pop {r4-r7, pc}
    entry = len(a.code)
    a.op(0xB530, 0xB083)                        # push {r4, r5, lr}; sub sp, #12
    a.ldr(0, SCREEN_ON); a.op(0x7F40)           # ldrb r0, [r0, #0x1d]
    a.op(0x2800); a.b(0, "done")                # cmp r0, #0; beq done
    a.ldr(2, SHADOW); a.ldr(0, CPU_BYTE); a.op(0x7801)  # ldrb r1, [r0]
    a.op(0x2980); a.b(3, "cpu")                 # cmp r1, #128; blo cpu
    a.op(0x3980, 0x7051); a.b(None, "kept")     # subs r1, #128; strb r1, [r2, #1]
    a.mark("cpu")
    a.op(0x7011)                                # strb r1, [r2]
    a.mark("kept")
    a.op(0x2000, 0x43C0, 0x9000)                # white; str r0, [sp]
    a.ldr(0, "DATA"); a.op(0x9001)              # "RAM"
    a.ldr(0, FONT14X28); a.op(0x9002)
    (lx, ly), (cx, cy), (rx, ry) = pos["ram_label"], pos["cpu"], pos["ram"]
    a.op(0x2000 | lx, 0x2100 | ly, 0x220E, 0x231C); a.bl(DRAW_STRING)
    a.ldr(2, SHADOW); a.op(0x7810, 0x2100 | cx, 0x2200 | cy); a.bl(at)  # draw_pct(cpu, x, y)
    a.ldr(2, SHADOW); a.op(0x7850, 0x2100 | rx, 0x2200 | ry); a.bl(at)  # draw_pct(ram, x, y)
    a.mark("done")
    a.op(0xB003, 0xBD30)                        # add sp, #12; pop {r4, r5, pc}
    return a.finish(b"RAM\0"), entry


# Header date row (y=36): x of each draw_char, as the low byte of a `movs r0, #x` (file offset -> old, new)
# YYYY/MM/DD at 10..140  ->  DD/MM/YYYY at 10..136
DATE_X = {
    0x1135E: (10, 94), 0x1137C: (24, 108), 0x1139E: (38, 122), 0x113B4: (52, 136),  # year digits
    0x113C8: (66, 38),                                                              # first '/'
    0x113E6: (80, 52), 0x113FC: (94, 66),                                           # month
    0x11410: (108, 80),                                                             # second '/'
    0x1142E: (122, 10), 0x11444: (140, 24),                                         # day
}


def date_ddmmyyyy_patch(fw: bytearray) -> None:
    for off, (old, new) in DATE_X.items():
        assert fw[off:off + 2] == bytes([old, 0x20]), f"unexpected code at {off:#x}"  # movs r0, #old
        fw[off] = new


# ---- Your layout: top-left (x, y) of each element on the 240x240 screen. Edit, then rebuild with
# `rt100_patch.py --centered --date` and check it with tools/preview_screen.py before flashing.
# Sizes (w x h): clock 80x32, date 140x28, battery_text 56x28, battery_icon 59x25,
# connection 43x24, temp_label 32x16, temp 72x32 (3 digits + unit), cpu_label / ram_label 42x28,
# cpu / ram 48x32 (2 digits + '%').
POSITIONS = {
    "clock": (80, 10),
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

# Where the stock firmware draws each movable element: (original top-left, x sites, y sites). A site is the
# file offset of a `movs rN, #imm` that sets the x (r0) or y (r1) of a draw call: its first byte is the value.
LAYOUT = {
    "battery_icon": ((178, 7), [0x11106, 0x1112A, 0x11138, 0x11146, 0x11154, 0x11162, 0x11196, 0x111A4, 0x111B2,
                                0x111C0, 0x111CE, 0x111F0],  # 0x11106 is the x base of the level bar
                     [0x11128, 0x11136, 0x11144, 0x11152, 0x11160, 0x11178, 0x11194, 0x111A2, 0x111B0, 0x111BE,
                      0x111CC, 0x111E0, 0x111EE]),
    "date": ((10, 36), [0x1135E, 0x1137C, 0x1139E, 0x113B4, 0x113C8, 0x113E6, 0x113FC, 0x11410, 0x1142E, 0x11444],
             [0x11358, 0x11376, 0x11392, 0x113AE, 0x113C2, 0x113E0, 0x113F6, 0x1140A, 0x11428, 0x1143E]),
    "clock": ((10, 5), [0x11464, 0x11478, 0x1148A, 0x114A8, 0x114BC], [0x11460, 0x11474, 0x11486, 0x114A4, 0x114B8]),
    "temp": ((170, 130), [0x11514, 0x11572, 0x115B2, 0x115D2, 0x115E8, 0x115FA, 0x11604],  # value, unit, minus
             [0x11510, 0x11570, 0x115B0, 0x115CE, 0x115E6, 0x115F8, 0x11602]),
    "temp_label": ((170, 105), [0x11526], [0x11522]),
    "cpu_label": ((170, 175), [0x1161C], [0x1161A]),
    "connection": ((180, 72), [0x116A0], [0x1169E]),
}
LAYOUT_NOPS = [0x11312, 0x11320, 0x1132E, 0x1133C,  # divider lines
               0x102F0,                             # volume pop-up icon
               0x11652, 0x11670, 0x11684]           # CPU digits: now drawn by ram_hook


def layout_patch(fw: bytearray, pos: dict = POSITIONS) -> None:
    """Needs battery_patch(fw, *pos["battery_text"]) for the battery text position."""
    for name, xy in pos.items():
        assert all(0 <= v < 240 for v in xy), f"POSITIONS[{name!r}] = {xy} is off the 240x240 screen"
    for name, ((ox, oy), xs, ys) in LAYOUT.items():
        dx, dy = pos[name][0] - ox, pos[name][1] - oy
        for sites, d, regs in ((xs, dx, (0x20, 0x27)), (ys, dy, (0x21,))):  # movs r0 / r7 (bar base), movs r1
            for off in sites:
                assert fw[off + 1] in regs, f"unexpected instruction at {off:#x}"
                v = fw[off] + d
                assert 0 <= v < 240, f"{off:#x} out of screen"
                fw[off] = v
    for off in LAYOUT_NOPS:
        assert fw[off + 1] & 0xF8 == 0xF0 and fw[off + 3] & 0xF8 == 0xF8, f"not bl at {off:#x}"
        fw[off:off + 4] = bytes.fromhex("00bf00bf")
    # photo drawing -> RAM %: its main-loop call now runs our routine, written over the dead photo code
    assert fw[RAM_SLOT:RAM_SLOT + 4] == _bl(RAM_SLOT, 0x1102A), "unexpected code"
    hook, entry = ram_hook(DEAD_PHOTO, pos)
    assert DEAD_PHOTO + len(hook) <= 0x1102A
    fw[DEAD_PHOTO:DEAD_PHOTO + len(hook)] = hook
    fw[RAM_SLOT:RAM_SLOT + 4] = _bl(RAM_SLOT, DEAD_PHOTO + entry)


def heart() -> Image.Image:
    from PIL import ImageDraw

    img = Image.new("L", (16, 32))
    d = ImageDraw.Draw(img)
    d.ellipse((1, 9, 8, 16), fill=255)
    d.ellipse((7, 9, 14, 16), fill=255)
    d.polygon([(1, 13), (14, 13), (8, 22)], fill=255)
    return img


def main() -> None:
    ap = argparse.ArgumentParser(description="patch the RT100 screen firmware")
    ap.add_argument("--glyph", nargs=2, action="append", metavar=("CHAR", "PNG"), default=[],
                    help="replace a 16x32 glyph (0-9 : %%) with a PNG")
    ap.add_argument("--heart", action="store_true", help="demo: replace '%%' with a heart")
    ap.add_argument("--battery", action="store_true", help="show battery %% where the weekday name was")
    ap.add_argument("--date", action="store_true", help="header date as DD/MM/YYYY")
    ap.add_argument("--centered", action="store_true", help="no photo; everything centred (implies --battery)")
    a = ap.parse_args()

    src = rt100_flash.OFFICIAL / "firmwareOledFile.bin"
    rt100_flash.verify_official()
    fw = bytearray(src.read_bytes())
    if a.heart:
        replace_glyph(fw, "%", heart())
    if a.centered:
        battery_patch(fw, *POSITIONS["battery_text"])
    elif a.battery:
        battery_patch(fw)
    if a.date:
        date_ddmmyyyy_patch(fw)
    if a.centered:
        layout_patch(fw)
    for char, png in a.glyph:
        replace_glyph(fw, char, Image.open(png))

    changed = sum(x != y for x, y in zip(fw, src.read_bytes()))
    OUT.mkdir(exist_ok=True)
    dst = OUT / "firmwareOledFile.custom.bin"
    dst.write_bytes(fw)
    rt100_flash.app_part(dst)  # same sanity check the flasher does
    print(f"{dst}: {changed} bytes changed, sha256 {hashlib.sha256(fw).hexdigest()[:16]}")


if __name__ == "__main__":
    main()
