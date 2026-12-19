#!/bin/sh
set -eu
umask 077
PATH="/opt/fleet/bin:/opt/codex-bin${PATH:+:$PATH}"
export PATH
valid_single_id_map() {
    # Word splitting is required to validate the three numeric columns.
    # shellcheck disable=SC2046
    set -- $(cat "$1")
    [ "$#" -eq 3 ] && [ "$1" = 0 ] && [ "$3" = 1 ]
}
if [ "$(id -u)" -eq 0 ]; then
    if [ ! -r /proc/self/uid_map ] || [ ! -r /proc/self/gid_map ]; then
        echo "Fleet Pyxis workers require a non-root user or a private user namespace." >&2
        exit 1
    fi
    if ! valid_single_id_map /proc/self/uid_map || ! valid_single_id_map /proc/self/gid_map; then
        echo "Fleet Pyxis workers reject root outside a single-id user namespace." >&2
        exit 1
    fi
fi
if [ "$(codex --version)" != "codex-cli 0.179.0" ]; then
    echo "Fleet requires codex-cli 0.179.0." >&2
    exit 1
fi
exec hephaestus-fleet-worker "$@"
