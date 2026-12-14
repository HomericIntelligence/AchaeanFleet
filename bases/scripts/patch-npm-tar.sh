#!/bin/bash
# Replace npm's vendored tar with a patched release.
#
# npm ships its own dependency tree inside its own package:
#   /usr/local/lib/node_modules/npm/node_modules/tar
# Both npm 11.21.2 (the pin in versions.yml) and 12.2.3 (latest) vendor tar
# 7.5.22, which is below the fix floor for CVE-2026-140118 .. CVE-2026-140252,
# so a NPM_VERSION bump alone cannot clear the base-image trivy gate. tar
# 7.5.24 is a patch release on the 7.x line npm already accepts, so replacing
# the vendored copy in place keeps npm's dependency graph intact without
# forking the CLI.
#
# Usage: patch-npm-tar.sh <tar-version>      (e.g. 7.5.24)
#
# Fail-closed by design: every bundled copy must be found, replaced, verified,
# and npm's own tar code path must still work, or the build fails.

set -euo pipefail

if [ "$#" -ne 1 ]; then
    echo "usage: $(basename "$0") <tar-version>" >&2
    exit 2
fi

target_version="$1"
if ! [[ "$target_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "error: '$target_version' is not an exact tar version (X.Y.Z)" >&2
    exit 2
fi

npm_root="$(npm root -g)/npm"
if [ ! -f "$npm_root/package.json" ]; then
    echo "error: npm package tree not found at $npm_root" >&2
    exit 1
fi
echo "npm $(npm --version) at $npm_root"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# Fetch the patched release from the registry (same source of truth as the
# pinned npm/yarn installs).
echo "Fetching tar@${target_version} from the npm registry"
npm pack "tar@${target_version}" --pack-destination "$work" >/dev/null

shopt -s nullglob
tarballs=("$work"/tar-*.tgz)
shopt -u nullglob
if [ "${#tarballs[@]}" -ne 1 ]; then
    echo "error: expected exactly one tar-*.tgz in $work, found ${#tarballs[@]}" >&2
    exit 1
fi

mkdir "$work/source"
tar -xzf "${tarballs[0]}" -C "$work/source" --strip-components=1
source_version="$(node -p "require('$work/source/package.json').version")"
source_name="$(node -p "require('$work/source/package.json').name")"
if [ "$source_name" != "tar" ] || [ "$source_version" != "$target_version" ]; then
    echo "error: packed ${source_name}@${source_version}, expected tar@${target_version}" >&2
    exit 1
fi

# Collect every tar package vendored anywhere in npm's tree. npm has shipped
# it both top-level and nested under node_modules/node-gyp in the past, so
# discover copies instead of assuming one path.
mapfile -t candidate_dirs < <(
    find "$npm_root" -type d -name tar -prune -print | sort
)
targets=()
for dir in "${candidate_dirs[@]}"; do
    [ -f "$dir/package.json" ] || continue
    name="$(node -p "require('$dir/package.json').name" 2>/dev/null || true)"
    if [ "$name" = "tar" ]; then
        targets+=("$dir")
    fi
done
if [ "${#targets[@]}" -eq 0 ]; then
    echo "error: no npm-vendored tar package found under $npm_root" >&2
    exit 1
fi

for dir in "${targets[@]}"; do
    current_version="$(node -p "require('$dir/package.json').version")"
    echo "Replacing $dir (${current_version} -> ${target_version})"
    staging="${dir}.staging-${target_version}"
    rm -rf "$staging"
    cp -a "$work/source" "$staging"
    rm -rf "$dir"
    mv "$staging" "$dir"
done

# Every copy must now report the target version: a partial replace would leave
# a gate-failing copy behind while looking successful.
for dir in "${targets[@]}"; do
    installed_version="$(node -p "require('$dir/package.json').version")"
    if [ "$installed_version" != "$target_version" ]; then
        echo "error: $dir reports ${installed_version}, expected ${target_version}" >&2
        exit 1
    fi
done
echo "Patched ${#targets[@]} vendored tar package(s) to ${target_version}"

# Smoke-test npm's tar code path: `npm pack` builds an archive through the
# vendored tar, so a successful pack proves the replacement is loadable and
# functional. No registry access or dependencies are involved.
smoke="$work/smoke"
mkdir -p "$smoke/package"
cat > "$smoke/package/package.json" <<'JSON'
{"name":"npm-tar-smoke","version":"0.0.0","files":["README.md"]}
JSON
printf '# npm tar smoke test\n' > "$smoke/package/README.md"
( cd "$smoke/package" && npm pack --pack-destination "$smoke" >/dev/null )
shopt -s nullglob
archives=("$smoke"/npm-tar-smoke-0.0.0.tgz)
shopt -u nullglob
if [ "${#archives[@]}" -ne 1 ]; then
    echo "error: npm pack smoke test produced ${#archives[@]} archives" >&2
    exit 1
fi
tar -tzf "${archives[0]}" >/dev/null
echo "npm pack smoke test passed with tar ${target_version}"
