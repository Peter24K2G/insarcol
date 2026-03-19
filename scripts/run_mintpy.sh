#!/usr/bin/env bash
set -euo pipefail

# Minimal runner to keep runs reproducible.
# Usage:
#   scripts/run_mintpy.sh isce   # uses config/mintpy.smallbaseline.isce.cfg
#   scripts/run_mintpy.sh aria   # uses config/mintpy.smallbaseline.aria.cfg

MODE="${1:-}"
if [[ "$MODE" != "isce" && "$MODE" != "aria" ]]; then
  echo "Usage: $0 {isce|aria}" >&2
  exit 2
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CFG="$ROOT_DIR/config/mintpy.smallbaseline.$MODE.cfg"
WORKDIR="$ROOT_DIR/work/mintpy_$MODE"

# WSL/HDF5 safety (can be overridden by user env)
export HDF5_USE_FILE_LOCKING="${HDF5_USE_FILE_LOCKING:-FALSE}"
export VRT_SHARED_SOURCE="${VRT_SHARED_SOURCE:-0}"

mkdir -p "$WORKDIR"
cd "$WORKDIR"

echo "Running MintPy in: $WORKDIR"
echo "Using config: $CFG"

CONDA_SH="/home/peter/miniconda3/etc/profile.d/conda.sh"
if [[ ! -f "$CONDA_SH" ]]; then
  echo "ERROR: conda.sh not found at $CONDA_SH" >&2
  exit 2
fi

source "$CONDA_SH"

ENV_NAME="insar-mintpy"
if [[ "$MODE" == "isce" ]]; then
  # ISCE/topsStack loading calls prep_isce.py which imports `isce`.
  ENV_NAME="insar-isce2"
fi

conda run -n "$ENV_NAME" smallbaselineApp.py "$CFG"
