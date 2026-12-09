#!/bin/sh
set -eu
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
exec "${STARTER_PYTHON:-python3}" -B "$here/render_starter_configs.py" --install "$@"
