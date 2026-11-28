#!/bin/bash
cd -- "$(dirname -- "$0")" || exit 1
if python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    python3 start.py "$@"
    status=$?
else
    echo 'Установи Python 3.10 или новее с https://www.python.org/downloads/macos/'
    status=1
fi
if [ "$status" -ne 0 ] && [ -t 0 ]; then
    read -r -p 'Нажми Enter, чтобы закрыть окно.'
fi
exit "$status"
