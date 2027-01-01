#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
set -eu
unset CDPATH
cd -P "$(/usr/bin/dirname "$0")"
for python in .venv/bin/python3 /opt/homebrew/bin/python3.12 /Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12
do
    if [ -x "$python" ]; then
        exec "$python" -I -B ./kernel_menu.py
    fi
done
printf '%s\n' '请用 Python 3.12 在更新器目录创建 .venv。'
exit 1
