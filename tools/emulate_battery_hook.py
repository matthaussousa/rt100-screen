"""Emulate the battery hook with Unicorn (scratch venv: pip install unicorn capstone).
Usage: python emulate_battery_hook.py hook.bin  (hook bytes from rt100_patch.battery_hook(CAVE))"""
import sys, struct
from capstone import *
from unicorn import *
from unicorn.arm_const import *
hook = open(sys.argv[1], "rb").read()
CAVE, FILL, DRAW = 0x10140, 0x1050C, 0x10A84
md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
for i in md.disasm(hook[:-12], CAVE):
    print(f"  {i.address:#x}: {i.mnemonic:6} {i.op_str}")
print("  literals:", [hex(struct.unpack_from('<I', hook, len(hook) - 12 + k)[0]) for k in (0, 4, 8)])
def run(level, state=0):
    mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    mu.mem_map(0, 0x40000)                    # firmware (file-offset space) + RAM 0x20000..
    mu.mem_write(CAVE, hook)
    for stub in (FILL, DRAW): mu.mem_write(stub, b"\x70\x47")   # bx lr
    mu.mem_write(0x20061, bytes([level])); mu.mem_write(0x20064, bytes([state]))
    mu.mem_map(0x80000, 0x10000)              # stack
    sp = 0x8F000; mu.reg_write(UC_ARM_REG_SP, sp)
    for r, v in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), (0xB8, 9, 37, 20)):
        mu.reg_write(r, v)
    RET = 0x30000; mu.mem_write(RET, b"\xfe\xe7")
    mu.reg_write(UC_ARM_REG_LR, RET | 1)
    calls = []
    def on(uc, addr, size, _):
        if addr in (FILL, DRAW):
            r = [uc.reg_read(x) for x in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
            spv = uc.reg_read(UC_ARM_REG_SP)
            st = struct.unpack("<III", uc.mem_read(spv, 12))
            if addr == DRAW:
                text = bytes(uc.mem_read(st[1], 8)).split(b"\0")[0].decode()
                calls.append(("draw_string", r, hex(st[0]), text, hex(st[2])))
            else:
                calls.append(("fill_rect", r, hex(st[0])))
    mu.hook_add(UC_HOOK_CODE, on)
    mu.emu_start(CAVE | 1, RET)
    assert mu.reg_read(UC_ARM_REG_SP) == sp, "stack not balanced"
    return calls
for lvl, st in ((0, 0), (5, 0), (9, 0), (10, 0), (57, 0), (99, 0), (100, 0), (150, 0), (0, 1), (40, 1), (0, 2), (63, 2)):
    print(f"level {lvl:3} state {st}:", run(lvl, st))
