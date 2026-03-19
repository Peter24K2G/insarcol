#!/usr/bin/env bash
set -euo pipefail

REMOTE_HOST="${1:-}"
REMOTE_ISCE_RUN_DIR="${2:-}"
LOCAL_ISCE_RUN_DIR="${3:-}"

if [ -z "$REMOTE_HOST" ] || [ -z "$REMOTE_ISCE_RUN_DIR" ] || [ -z "$LOCAL_ISCE_RUN_DIR" ]; then
  echo "Usage: $0 <REMOTE_HOST> <REMOTE_ISCE_RUN_DIR> <LOCAL_ISCE_RUN_DIR>" >&2
  exit 1
fi

mkdir -p "$LOCAL_ISCE_RUN_DIR/logs/dual_remote_sync"

rsync -av --progress "$REMOTE_HOST:$REMOTE_ISCE_RUN_DIR/merged/interferograms/" "$LOCAL_ISCE_RUN_DIR/merged/interferograms/"
rsync -av --progress "$REMOTE_HOST:$REMOTE_ISCE_RUN_DIR/logs/dual_exec_run_07/" "$LOCAL_ISCE_RUN_DIR/logs/dual_remote_sync/run_07/" || true
rsync -av --progress "$REMOTE_HOST:$REMOTE_ISCE_RUN_DIR/logs/dual_exec_run_08/" "$LOCAL_ISCE_RUN_DIR/logs/dual_remote_sync/run_08/" || true
rsync -av --progress "$REMOTE_HOST:$REMOTE_ISCE_RUN_DIR/logs/dual_exec_run_09/" "$LOCAL_ISCE_RUN_DIR/logs/dual_remote_sync/run_09/" || true

echo "Remote merge sync complete."
