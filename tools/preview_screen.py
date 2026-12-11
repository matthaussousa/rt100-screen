"""Render what a screen firmware draws, by running its header + battery routines in Unicorn.
Usage: python preview_screen.py FIRMWARE.bin OUT.png   (needs: pip install unicorn pillow)
Draw primitives are stubbed and painted here with the firmware's own bitmaps; the photo is not drawn."""
import struct
import sys

from PIL import Image
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_MODE_THUMB, Uc
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP

BASE = 0x01000200  # address of file offset 0
FILL, BMP, CHR, STR = (BASE + o for o in (0x1050C, 0x107CC, 0x109EE, 0x10A84))
HEADER, BATTERY = BASE + 0x11294, BASE + 0x110F2

fw = bytearray(open(sys.argv[1], "rb").read())
img = Image.new("RGB", (240, 240))


def rgb(c):
    c &= 0xFFFF
    return ((c >> 11) * 255 // 31, (c >> 5 & 63) * 255 // 63, (c & 31) * 255 // 31)


def blit(x, y, w, h, color, addr):
    data = fw[addr - BASE:]
    rows = (h + 7) // 8
    for cx in range(w):
        for cy in range(h):
            on = data[cx * rows + cy // 8] >> (7 - cy % 8) & 1
            if 0 <= x + cx < 240 and 0 <= y + cy < 240:
                img.putpixel((x + cx, y + cy), rgb(color) if on else (0, 0, 0))


def on_code(uc, addr, size, _):
    if addr not in (FILL, BMP, CHR, STR):
        return
    x, y, w, h = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3))
    color, a1, a2 = struct.unpack("<III", uc.mem_read(uc.reg_read(UC_ARM_REG_SP), 12))
    glyph = w * ((h + 7) // 8)
    if addr == FILL:
        if w and h:
            img.paste(rgb(color), (x, y, x + w, y + h))
    elif addr == BMP:
        blit(x, y, w, h, color, a1)
    elif addr == CHR:
        blit(x, y, w, h, color, a2 + (a1 - 0x20) * glyph)
    else:
        text = bytes(uc.mem_read(a1, 16)).split(b"\0")[0]
        for i, c in enumerate(text):
            blit(x + i * w, y, w, h, color, a2 + (c - 0x20) * glyph)


mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
mu.mem_map(0, 0x100000)                                   # RAM
mu.mem_map(0x01000000, 0x40000)                           # flash
for stub in (FILL, BMP, CHR, STR):
    fw[stub - BASE:stub - BASE + 2] = b"\x70\x47"         # bx lr (emulator copy only)
mu.mem_write(BASE, bytes(fw))
mu.mem_write(0x20024, b"0123456789")                      # digit table
t = 0x2A0CC                                               # clock 15:47, 11/12/2026, redraw flags on
for off, v in ((0x1C, 1), (0x1D, 1), (0xC, 30), (0xD, 47), (0xE, 15), (0xF, 11), (0x10, 12)):
    mu.mem_write(t + off, bytes([v]))
mu.mem_write(t + 0x14, struct.pack("<I", 2026))
mu.mem_write(0x2A0EC + 1, bytes([44, 0, 18]))             # temp 44, unit °C, cpu 18
mu.mem_write(0x2004C + 0x15, bytes([87]))                 # battery 87 %, on battery
mu.mem_write(0x2004C + 0x16, bytes([4]))                  # connection: USB
hi, lo = struct.unpack_from("<HH", fw, 0x102E4)           # main-loop call that drew the photo
off = ((hi & 0x7FF) << 12 | (lo & 0x7FF) << 1)
off -= (1 << 23) if off & (1 << 22) else 0
extra = [] if 0x102E4 + 4 + off == 0x1102A else [BASE + 0x102E4 + 4 + off] * 2
mu.hook_add(UC_HOOK_CODE, on_code)
shared = iter([128 + 63, 18])                             # CPU byte: RAM 63 % (coded), then CPU 18 %
for fn in [HEADER, BATTERY] + extra:
    if fn in extra:
        mu.mem_write(0x2A0EF, bytes([next(shared)]))
    mu.mem_write(0x30000, b"\xfe\xe7")
    mu.reg_write(UC_ARM_REG_SP, 0x80000)
    mu.reg_write(UC_ARM_REG_LR, 0x30001)
    mu.emu_start(fn | 1, 0x30000, count=200000)
    assert mu.reg_read(UC_ARM_REG_SP) == 0x80000, "stack not balanced"
img.resize((480, 480), Image.NEAREST).save(sys.argv[2])
print("saved", sys.argv[2])
