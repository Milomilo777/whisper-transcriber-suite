#!/bin/bash
# Replace the installed mlx packages with the same versions built for macOS 14, so that the arm64
# app keeps macOS 14 as its minimum when the build Mac is newer.
set -euo pipefail
wheels="$(mktemp -d)"
trap 'rm -rf "$wheels"' EXIT
for package in mlx mlx-metal; do
  version="$(python -c 'import sys; from importlib.metadata import version; print(version(sys.argv[1]))' "$package")"
  python -m pip download --quiet --no-deps --only-binary=:all: --platform macosx_14_0_arm64 \
    --dest "$wheels" "$package==$version"
done
python -m pip install --no-deps --force-reinstall "$wheels"/*.whl
