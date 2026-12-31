"""Run the linked RV32 /recover selector on the host. No network or device I/O."""

import argparse
import hashlib
import json
import struct
import subprocess
from pathlib import Path

import unicorn as uc
from unicorn import riscv_const as reg


def run(directory, recovery):
    # ESP-IDF 5.5.7 places esp_app_desc_t at byte 32 and the ELF digest at 176.
    image = (directory / "dwsespp4.bin").read_bytes()
    elf = directory / "dwsespp4.elf"
    if image[176:208] != hashlib.sha256(elf.read_bytes()).digest():
        raise RuntimeError("The ELF and the application binary differ")
    project = directory / "project_description.json"
    nm = Path("riscv32-esp-elf-nm")
    if project.exists():
        compiler = Path(json.loads(project.read_text())["c_compiler"])
        nm = compiler.with_name(nm.name)
    symbols = {}
    for line in subprocess.check_output([nm, elf], text=True).splitlines():
        if len(parts := line.split()) == 3:
            symbols[parts[2]] = int(parts[0], 16)

    cpu = uc.Uc(uc.UC_ARCH_RISCV, uc.UC_MODE_RISCV32)
    # Map flash and internal RAM segments from the actual OTA payload.
    cpu.mem_map(0x48000000, 8 << 20)
    cpu.mem_map(0x4FF40000, 0xC0000)
    pos = 24
    for _ in range(image[1]):
        addr, size = struct.unpack_from("<II", image, pos)
        pos += 8
        if 0x48000000 <= addr < 0x48800000 or 0x4FF40000 <= addr < 0x50000000:
            cpu.mem_write(addr, image[pos : pos + size])
        pos += size

    req, slot, stack = 0x10000, 0x11000, 0x20000
    cpu.mem_map(req, stack - req)
    a0, a1 = reg.UC_RISCV_REG_A0, reg.UC_RISCV_REG_A1

    def stub(name, result):
        def invoke(cpu, *_):
            cpu.reg_write(a0, result())
            cpu.reg_write(reg.UC_RISCV_REG_PC, cpu.reg_read(reg.UC_RISCV_REG_RA))

        addr = symbols[name]
        cpu.hook_add(uc.UC_HOOK_CODE, invoke, begin=addr, end=addr)

    def describe():
        cpu.mem_write(cpu.reg_read(a1), descriptor)
        return 0

    def string(addr):
        return cpu.mem_read(addr, 32).split(b"\0")[0]

    # Exercise the decision after authentication. Stop before changing a slot.
    stub("authorized", lambda: 1)
    stub("esp_ota_get_next_update_partition", lambda: slot)
    stub("esp_ota_get_partition_description", describe)
    stub("strcmp", lambda: int(string(cpu.reg_read(a0)) != string(cpu.reg_read(a1))))
    select = symbols["esp_ota_set_boot_partition"]
    reject = symbols["httpd_resp_send_err"]
    for addr in (select, reject):
        cpu.hook_add(
            uc.UC_HOOK_CODE, lambda cpu, *_: cpu.emu_stop(), begin=addr, end=addr
        )

    def check(label, desc, expected):
        nonlocal descriptor
        descriptor = desc
        cpu.mem_write(slot + 24, label + b"\0")  # ESP-IDF 5.5.7 esp_partition_t.label
        cpu.reg_write(reg.UC_RISCV_REG_SP, stack)
        cpu.reg_write(a0, req)
        cpu.emu_start(symbols["recover"], 0, count=500)
        pc = cpu.reg_read(reg.UC_RISCV_REG_PC)
        if pc != expected or (pc == select and cpu.reg_read(a0) != slot):
            version = desc[16:48].rstrip(b"\0")
            raise RuntimeError(
                f"Unexpected recovery decision for {label!r} {version!r} at {pc:#x}"
            )

    descriptor = b""
    original = recovery.read_bytes()[32:288]
    if original[16:48].rstrip(b"\0") != b"p4-recovery-1":
        raise RuntimeError("Build the recovery application first")
    check(b"ota_0", original, reject)
    check(b"ota_1", original[:48] + b"other" + original[53:], reject)
    check(b"ota_1", original[:16] + b"0.0.0".ljust(32, b"\0") + original[48:], reject)
    check(b"ota_1", original[:16] + b"3.0.0".ljust(32, b"\0") + original[48:], select)
    check(b"ota_1", original, select)
    print(
        "PASS RV32 recovery selection against built recovery, v3 and three invalid spares"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, default=Path("build-fast"))
    run(parser.parse_args().app, Path("build-recovery/dwsespp4.bin"))
