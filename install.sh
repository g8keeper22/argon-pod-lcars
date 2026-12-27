#!/bin/bash
set -eu
here="$(cd -- "$(dirname -- "$0")" && pwd -P)"
exec /usr/bin/python3 -I -B "$here/install.py" "$@"
