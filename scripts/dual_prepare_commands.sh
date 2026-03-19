#!/usr/bin/env bash
set -euo pipefail

ISCE_RUN_DIR="${1:-}"
RUN_NAME="${2:-run_07}"

if [ -z "$ISCE_RUN_DIR" ]; then
  echo "Usage: $0 <ISCE_RUN_DIR> [run_07|run_08|run_09]" >&2
  exit 1
fi

RUN_FILE="$ISCE_RUN_DIR/run_files/${RUN_NAME}"
OUT_DIR="$ISCE_RUN_DIR/logs/dual_chunks_${RUN_NAME}"
ALL_CMDS="$OUT_DIR/all_commands.txt"
A_CMDS="$OUT_DIR/chunk_A.txt"
B_CMDS="$OUT_DIR/chunk_B.txt"

mkdir -p "$OUT_DIR"

if [ ! -f "$RUN_FILE" ]; then
  echo "Missing run file: $RUN_FILE" >&2
  exit 2
fi

grep -v '^\s*#' "$RUN_FILE" | grep -v '^\s*$' > "$ALL_CMDS"
awk 'NR % 2 == 1 {print}' "$ALL_CMDS" > "$A_CMDS"
awk 'NR % 2 == 0 {print}' "$ALL_CMDS" > "$B_CMDS"

echo "Prepared chunks for ${RUN_NAME}"
wc -l "$ALL_CMDS" "$A_CMDS" "$B_CMDS"
echo "Output dir: $OUT_DIR"
