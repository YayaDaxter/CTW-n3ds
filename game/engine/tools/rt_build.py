"""Compile the runtime for the Unicorn harness (armv5te, bare metal, loaded at 0x10000000).  Returns (bytes, symbols)."""
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
RT = HERE.parent / "runtime"
BUILD = RT / "build"
import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parent))
from toolchain import tool  # noqa: E402  (devkitARM location: $DEVKITARM, /opt/devkitpro, or the Windows folder)
SRCS = ["rt.c", "rt_sim.c", "rt_asm.S", "armi.c", "armi_asm.S"]


def build(trace=False):
    BUILD.mkdir(exist_ok=True)
    tag = "_trace" if trace else ""
    elf = BUILD / f"rt_sim{tag}.elf"
    srcs = [RT / s for s in SRCS]
    deps = srcs + [RT / "rt.h", RT / "armi.h", RT / "rt_hle.def", RT / "armi_sim.ld"]
    newest = max(p.stat().st_mtime for p in deps)
    if not elf.exists() or elf.stat().st_mtime < newest:
        cmd = [tool("arm-none-eabi-gcc"), "-marm", "-march=armv5te", "-mtune=arm946e-s", "-O2",
               "-ffreestanding", "-fno-builtin", "-fno-stack-protector", "-nostdlib", "-Wall", "-Wextra",
               "-Wno-unused-parameter", "-T", str(RT / "armi_sim.ld"), "-Wl,--no-warn-rwx-segments"]
        if trace:
            cmd.append("-DARMI_TRACE")
        cmd += ["-o", str(elf)] + [str(s) for s in srcs] + ["-lgcc"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode or r.stderr.strip():
            print(r.stdout + r.stderr)
        if r.returncode:
            raise SystemExit("runtime build failed")
    binf = BUILD / f"rt_sim{tag}.bin"
    subprocess.run([tool("arm-none-eabi-objcopy"), "-O", "binary", str(elf), str(binf)], check=True)
    nm = subprocess.run([tool("arm-none-eabi-nm"), str(elf)], capture_output=True, text=True, check=True)
    syms = {}
    for line in nm.stdout.splitlines():
        p = line.split()
        if len(p) == 3:
            syms[p[2]] = int(p[0], 16)
    return binf.read_bytes(), syms


if __name__ == "__main__":
    b, s = build()
    print(len(b), "bytes;", {k: hex(v) for k, v in s.items() if k in ("rt_sim_main", "rt_boot", "hle_enter", "armi_cfg")})
