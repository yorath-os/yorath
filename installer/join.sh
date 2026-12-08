#!/bin/sh
# Called from the installation directory by install.sh for worker setup and maintenance.
set -eu
[ "$(id -u)" -eq 0 ] || { echo '[yorath] error: run as root' >&2; exit 1; }
[ -f distribution.yaml ] || { echo '[yorath] error: run from the Yorath installation directory' >&2; exit 1; }
exec python3 installer/worker-join.py "$@"
