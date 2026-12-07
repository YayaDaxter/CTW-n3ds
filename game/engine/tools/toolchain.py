"""Where the devkitARM tools are: $DEVKITARM/bin (set by devkitPro on macOS/Linux, usually /opt/devkitpro/devkitARM),
else the standard macOS/Linux location, else the old Windows tools folder."""
import os
from pathlib import Path

_CANDIDATES = [Path("/opt/devkitpro/devkitARM/bin"),
               Path(r"C:\Users\user\Desktop\gta_ctw\instruments\devkitPro\devkitARM\bin")]


def _bin():
    d = os.environ.get("DEVKITARM")
    if d and (Path(d) / "bin").exists():
        return Path(d) / "bin"
    for p in _CANDIDATES:
        if p.exists():
            return p
    return Path("")                      # rely on PATH


BIN = _bin()
EXE = ".exe" if os.name == "nt" else ""


def tool(name):
    """full path of a devkitARM program, e.g. tool("arm-none-eabi-gcc")"""
    return str(BIN / (name + EXE)) if str(BIN) else name + EXE
