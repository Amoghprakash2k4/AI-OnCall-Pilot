#!/usr/bin/env bash
# Usage: scripts/deploy.sh <service> <version> [KEY=VALUE...] [--reset] [--dry-run]
# Thin wrapper; the logic (and its tests) live in scripts/deploy.py.
set -euo pipefail
cd "$(dirname "$0")/.."
UV_PYTHON=3.12 exec uv run python -m scripts.deploy "$@"
