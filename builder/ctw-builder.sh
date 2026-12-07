#!/bin/sh
# CTW Builder - start the builder's window on Linux (app/server.py: a local page in the browser).
# Works from the project (builder/) and from the folder made by "ctw.py bundle --platform linux".
# POSIX sh; needs the system's python3, version 3.9 or newer (standard library only, nothing is installed).
cd "$(dirname "$0")" || exit 1
PY=""
for c in python3 /usr/bin/python3 /usr/local/bin/python3 python; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
        PY="$c"
        break
    fi
done
if [ -z "$PY" ]; then
    echo "Не найден Python 3 (нужна версия 3.9 или новее)."
    echo "Python 3.9 or newer was not found.  Install it with your system's package manager, for example:"
    echo "    sudo apt install python3        (Debian, Ubuntu, Mint)"
    echo "    sudo dnf install python3        (Fedora)"
    echo "    sudo pacman -S python           (Arch)"
    echo "и запустите ctw-builder.sh ещё раз."
    if [ -t 0 ]; then
        printf "Нажмите Enter, чтобы закрыть окно. "
        read _
    fi
    exit 1
fi
exec "$PY" -I -X utf8 app/server.py "$@"
