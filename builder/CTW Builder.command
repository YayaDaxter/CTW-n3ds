#!/bin/sh
# CTW Builder - double click to start the builder's window (builder/app/server.py: a local page in the browser).
# Works from the project (builder/) and from the release folder made by "ctw.py bundle".
cd "$(dirname "$0")" || exit 1
PY=""
for c in python3 /usr/bin/python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
        PY="$c"
        break
    fi
done
if [ -z "$PY" ]; then
    echo "Не найден Python 3 (нужна версия 3.9 или новее)."
    echo "На Mac он появляется после установки инструментов командной строки Apple: в Терминале наберите"
    echo "    xcode-select --install"
    echo "и запустите CTW Builder ещё раз."
    printf "Нажмите Enter, чтобы закрыть окно. "
    read _
    exit 1
fi
exec "$PY" -I app/server.py "$@"
