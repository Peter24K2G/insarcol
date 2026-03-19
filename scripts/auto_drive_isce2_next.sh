#!/usr/bin/env bash
set -euo pipefail

# Auto-driver: waits for run_02 to finish unpacking secondaries, verifies output count,
# then launches run_03_average_baseline.
#
# Usage:
#   bash scripts/auto_drive_isce2_next.sh /path/to/topsStack_run_dir

RUN_DIR="${1:-}"
if [ -z "$RUN_DIR" ] || [ ! -d "$RUN_DIR" ]; then
  echo "ERROR: Provide RUN_DIR (existing directory)." >&2
  exit 2
fi

cd "$RUN_DIR"

ENV_SCRIPT="/home/peter/insar-mintpy-workflow/scripts/isce2_topsStack_env.sh"
if [ -f "$ENV_SCRIPT" ]; then
  # shellcheck disable=SC1090
  source "$ENV_SCRIPT"
fi

mkdir -p logs

echo "[$(date -Is)] Auto-driver started in: $RUN_DIR" | tee -a logs/auto_driver.log

total_expected=$(ls -1 configs/config_secondary_* 2>/dev/null | wc -l | tr -d ' ')
if [ -z "$total_expected" ] || [ "$total_expected" = "0" ]; then
  echo "[$(date -Is)] ERROR: No configs/config_secondary_* found." | tee -a logs/auto_driver.log
  exit 3
fi

echo "[$(date -Is)] Expecting $total_expected secondary dates." | tee -a logs/auto_driver.log

# Poll until run_02 is gone.
while pgrep -f "run_files/run_02_unpack_secondary_slc" >/dev/null 2>&1; do
  done_count=$(ls -1d secondarys/* 2>/dev/null | wc -l | tr -d ' ')
  current=$(pgrep -af "SentinelWrapper.py -c .*config_secondary_" | head -n 1 || true)
  echo "[$(date -Is)] run_02 running: unpacked ${done_count}/${total_expected}; ${current}" | tee -a logs/auto_driver.log
  sleep 300
done

# Verify completion.
done_count=$(ls -1d secondarys/* 2>/dev/null | wc -l | tr -d ' ')
if [ "$done_count" -ne "$total_expected" ]; then
  echo "[$(date -Is)] ERROR: run_02 ended but only ${done_count}/${total_expected} secondary folders exist." | tee -a logs/auto_driver.log
  echo "[$(date -Is)] Check: logs/run_02_*.log (may be empty) and any per-date logs in secondarys/." | tee -a logs/auto_driver.log
  exit 4
fi

echo "[$(date -Is)] run_02 complete (${done_count}/${total_expected}). Launching run_03." | tee -a logs/auto_driver.log

logfile="logs/run_03_$(date +%Y%m%d_%H%M%S).log"
set +e
bash run_files/run_03_average_baseline >"$logfile" 2>&1
rc=$?
set -e

echo "[$(date -Is)] run_03 rc=$rc logfile=$logfile" | tee -a logs/auto_driver.log
exit $rc
