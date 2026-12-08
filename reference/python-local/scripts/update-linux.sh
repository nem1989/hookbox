#!/usr/bin/env sh
set -eu
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8 PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1
unset PYTHONHOME PYTHONPATH
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
BOOTSTRAP_PYTHON=${HOOKBOX_PYTHON:-python3}
if ! command -v "$BOOTSTRAP_PYTHON" >/dev/null 2>&1; then
    echo 'Error: install base Python 3.11+ or set HOOKBOX_PYTHON to its executable.' >&2
    exit 2
fi
exec "$BOOTSTRAP_PYTHON" -I "$SCRIPT_DIR/update.py" "$@"
