#!/bin/sh
set -eu
umask 077
PATH="/opt/fleet/bin:/opt/codex-bin${PATH:+:$PATH}"
export PATH
if [ "$(id -u)" -eq 0 ]; then
    echo "Fleet workers must run as a non-root user." >&2
    exit 1
fi
if [ "$(codex --version)" != "codex-cli 0.179.0" ]; then
    echo "Fleet requires codex-cli 0.179.0." >&2
    exit 1
fi
exec hephaestus-fleet-worker "$@"
