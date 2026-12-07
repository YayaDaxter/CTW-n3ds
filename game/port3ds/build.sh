#!/bin/sh
# Build the 3DS port: every step of builder/manifest.json group "build", run by tools/rebuild_all.py:
#   ROM + symbol map checks, git info for the log header, mkimg.py (the prepared image, rebuilt every time: console
#   test9 shipped an image older than the function lists), freeze + recipe apply == mkimg byte for byte (the
#   builder path), the no-ROM-content test, both builds (console, emulator -DCTW_EMU), relocation/shader checks.
# Test30: set -eu and no pipe - until test29 "mkimg.py ... | tail -2" let a failing mkimg pass unnoticed.
# Extra arguments go to rebuild_all.py (e.g. --tag test30, --werror, --only make-console,check-console).
set -eu
cd "$(dirname "$0")/../.."
exec python3 -I tools/rebuild_all.py --group build "$@"
