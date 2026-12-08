#!/usr/bin/env sh
set -eu
umask 0077

usage() {
    printf 'Usage: sh %s [--dev | --help]\n' "$0"
}

REQUIREMENTS=requirements.txt
case "$#" in
    0) ;;
    1)
        case "$1" in
            --dev) REQUIREMENTS=requirements-dev.txt ;;
            --help) usage; exit 0 ;;
            *) usage >&2; exit 2 ;;
        esac
        ;;
    *) usage >&2; exit 2 ;;
esac

export PYTHONUTF8=1 PYTHONIOENCODING=utf-8 PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1
unset PYTHONHOME PYTHONPATH

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
PROJECT_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd -P)
VENV_DIR="$PROJECT_ROOT/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
BOOTSTRAP_PYTHON=${HOOKBOX_PYTHON:-python3}

if [ ! -f "$PROJECT_ROOT/main.py" ] || [ ! -d "$PROJECT_ROOT/hookbox" ] || \
   [ ! -f "$PROJECT_ROOT/$REQUIREMENTS" ] || [ ! -f "$SCRIPT_DIR/initialize-config.py" ]; then
    echo 'Error: incomplete Hookbox installation directory.' >&2
    exit 2
fi
if [ -L "$VENV_DIR" ]; then
    echo 'Error: .venv must not be a symbolic link.' >&2
    exit 2
fi
if [ -e "$VENV_DIR" ] && [ ! -d "$VENV_DIR" ]; then
    echo 'Error: .venv exists but is not a directory.' >&2
    exit 2
fi

cd "$PROJECT_ROOT"
if [ ! -x "$VENV_PYTHON" ]; then
    if [ -e "$VENV_DIR" ]; then
        echo 'Error: .venv exists but its Python is missing or not executable.' >&2
        echo 'Rename the broken .venv directory and run setup again.' >&2
        exit 2
    fi
    if ! command -v "$BOOTSTRAP_PYTHON" >/dev/null 2>&1; then
        echo 'Error: Python 3.11 or newer was not found.' >&2
        echo 'Install Python with venv support or set HOOKBOX_PYTHON to its executable.' >&2
        exit 2
    fi
    if ! "$BOOTSTRAP_PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
        echo 'Error: the selected Python is older than 3.11 or cannot be started.' >&2
        exit 2
    fi
    echo "Creating virtual environment in $VENV_DIR..."
    "$BOOTSTRAP_PYTHON" -m venv "$VENV_DIR" || {
        code=$?
        echo 'Error: virtual environment creation failed. Install the Python venv package if missing.' >&2
        exit "$code"
    }
fi

if ! "$VENV_PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) and sys.prefix != sys.base_prefix else 1)'; then
    echo 'Error: .venv is not a working Python 3.11+ virtual environment. Recreate it before setup.' >&2
    exit 2
fi

echo "Installing dependencies from $REQUIREMENTS..."
"$VENV_PYTHON" -m pip install --upgrade --requirement "$PROJECT_ROOT/$REQUIREMENTS"
echo 'Checking installed dependencies...'
"$VENV_PYTHON" -m pip check
echo 'Initializing configuration only for a new installation...'
"$VENV_PYTHON" -I "$SCRIPT_DIR/initialize-config.py"
"$VENV_PYTHON" "$PROJECT_ROOT/main.py" --config "$PROJECT_ROOT/config.yaml" --check-config

echo 'Hookbox is ready. No service was registered or started.'
printf 'Start: "%s" "%s" --config "%s"\n' "$VENV_PYTHON" "$PROJECT_ROOT/main.py" "$PROJECT_ROOT/config.yaml"
echo 'Open /admin after starting the server. First startup creates data/.hookbox-admin-password beside the default database.'
