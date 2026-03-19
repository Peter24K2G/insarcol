#!/usr/bin/env bash
set -euo pipefail

ISCE_RUN_DIR="${1:-}"
CHUNK_FILE="${2:-}"
RUN_TAG="${3:-run_07}"
JOBS="${4:-8}"
ENV_SCRIPT="/home/promerol/insarcol-portable-20260117/insar-mintpy-workflow/scripts/isce2_topsStack_env.sh"

if [ -z "$ISCE_RUN_DIR" ] || [ -z "$CHUNK_FILE" ]; then
  echo "Usage: $0 <ISCE_RUN_DIR> <CHUNK_FILE> [RUN_TAG] [JOBS]" >&2
  exit 1
fi

if [ ! -f "$CHUNK_FILE" ]; then
  echo "Missing chunk file: $CHUNK_FILE" >&2
  exit 2
fi

LOG_DIR="$ISCE_RUN_DIR/logs/dual_exec_${RUN_TAG}"
mkdir -p "$LOG_DIR"

/home/promerol/miniconda3/bin/conda run -n insar-isce2 bash -lc "
set -euo pipefail
source '$ENV_SCRIPT'
cd '$ISCE_RUN_DIR'
parallel --halt never -j $JOBS --joblog '$LOG_DIR/joblog_$(hostname).txt' --results '$LOG_DIR/results_$(hostname)' :::: '$CHUNK_FILE'
"

echo "Chunk execution complete: $CHUNK_FILE"
