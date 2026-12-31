"""Exercise the actual IDF libpg.a on a generic RV32 CPU (no IDF or board)."""
import json
from pathlib import Path
import subprocess
import sys
import unicorn as u
from unicorn import riscv_const as r

tool = Path(json.loads(Path("build/compile_commands.json").read_text())[0]["command"].split()[0])
prefix = str(tool).removesuffix('gcc')
elf = '.pg/rv32.elf'
base = 0x10000
subprocess.run([tool, '@build/toolchain/cflags', '-nostartfiles', '--specs=nosys.specs',
                '-Wl,--gc-sections,-e,p4pg_smoke,-u,p4pg_init,-u,p4pg_bytes,-Ttext=0x10000',
                '-x', 'c', '-', '-x', 'none', 'build/esp-idf/pg/libpg.a', '-lm', '-o', elf],
               input=b'#include <sys/reent.h>\nstruct _reent *__getreent(void) { static struct _reent data; return &data; }\n',
               stdout=sys.stderr, check=True)
subprocess.run([prefix+'objcopy', '-O', 'binary', elf, '.pg/rv32.bin'], check=True)
symbols = {}
for line in subprocess.check_output([prefix+'nm', elf], text=True).splitlines():
    parts = line.split()
    if len(parts) == 3:
        symbols[parts[2]] = int(parts[0], 16)

cpu = u.Uc(u.UC_ARCH_RISCV, u.UC_MODE_RISCV32)
cpu.mem_map(base, 0x1000000)
cpu.mem_write(base, Path('.pg/rv32.bin').read_bytes())
cpu.reg_write(r.UC_RISCV_REG_GP, symbols['__global_pointer$'])
cpu.reg_write(r.UC_RISCV_REG_MSTATUS, 0x6000)
cpu.reg_write(r.UC_RISCV_REG_SP, 0xe00000)
cpu.reg_write(r.UC_RISCV_REG_TP, 0xf00000)
stop = 0xf80000

def call(name, *args):
    for i, arg in enumerate(args):
        cpu.reg_write(r.UC_RISCV_REG_A0+i, arg)
    cpu.reg_write(r.UC_RISCV_REG_RA, stop)
    try:
        cpu.emu_start(symbols[name], stop, timeout=5000000, count=50000000)
        if cpu.reg_read(r.UC_RISCV_REG_PC) != stop:
            raise RuntimeError('timed out')
    except Exception:
        pc = cpu.reg_read(r.UC_RISCV_REG_PC)
        subprocess.run([prefix+'addr2line', '-f', '-e', elf, hex(pc)])
        print('pc', hex(pc), 'ra', hex(cpu.reg_read(r.UC_RISCV_REG_RA)))
        raise
    return cpu.reg_read(r.UC_RISCV_REG_A0)

buf = 0xb00000
def result():
    return bytes(cpu.mem_read(buf, 32768)).split(b'\0')[0].decode()

print('RV32 bytes', call('p4pg_bytes'), file=sys.stderr)
call('p4pg_init', 0x500000)
if not call('p4pg_smoke', buf, 32768):
    sys.exit('boot smoke failed: ' + result())
print('RV32 smoke passed', file=sys.stderr)
for line in sys.stdin:
    cpu.mem_write(0xa00000, line.rstrip('\n').encode()+b'\0')
    ok = call('p4pg_query', 0xa00000, buf, 32768)
    print(('' if ok else 'ERROR ') + result(), flush=True)
