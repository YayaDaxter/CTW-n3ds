#!/bin/sh
# CTW Builder - start the builder's window on Linux (app/server.py --window: a window of its own in Chrome /
# Chromium / Edge, else a tab of the default browser).  Works from the project (builder/) and from the package
# made by "ctw.py bundle --platform linux" (the builder is in files/ there).  Needs no terminal: started from a
# file manager ("Run as a program") the builder writes its messages to ~/.config/ctw-builder/builder.log.
# POSIX sh; needs the system's python3, version 3.9 or newer (standard library only, nothing is installed).
cd "$(dirname "$0")" || exit 1
if [ -f files/app/server.py ]; then
    cd files || exit 1
fi
PY=""
for c in python3 /usr/bin/python3 /usr/local/bin/python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
        PY="$c"
        break
    fi
done
if [ -z "$PY" ]; then
    MSG="Python 3.9 or newer was not found. Install python3 with the system's package manager and start ctw-builder.sh again.
Не найден Python 3 (нужна версия 3.9 или новее). Установите python3 и запустите ctw-builder.sh ещё раз."
    if [ -t 1 ]; then
        echo "$MSG"
        echo "    sudo apt install python3        (Debian, Ubuntu, Mint)"
        echo "    sudo dnf install python3        (Fedora)"
        echo "    sudo pacman -S python           (Arch)"
    elif command -v zenity >/dev/null 2>&1; then    # no terminal: a dialog, when the system has one
        zenity --error --title="CTW Builder" --text="$MSG" 2>/dev/null
    elif command -v kdialog >/dev/null 2>&1; then
        kdialog --title "CTW Builder" --error "$MSG" 2>/dev/null
    fi
    exit 1
fi
exec "$PY" -I -X utf8 app/server.py --window "$@"
