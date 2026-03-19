#!/usr/bin/env bash
set -euo pipefail

# Auto-chain runner for ISCE2 topsStack run_files.
# Runs run_* scripts sequentially, waits for any currently-running run_* to finish,
# and stops immediately on non-zero exit or obvious error keywords.
#
# Usage:
#   bash scripts/auto_chain_isce2_runfiles.sh /path/to/topsStack_run_dir [START_NUM] [END_NUM]
# Example:
#   nohup bash scripts/auto_chain_isce2_runfiles.sh "$PWD" 6 16 > logs/auto_chain.nohup.out 2>&1 &

RUN_DIR="${1:-}"
START_NUM="${2:-6}"
END_NUM="${3:-16}"

if [ -z "$RUN_DIR" ] || [ ! -d "$RUN_DIR" ]; then
  echo "ERROR: Provide RUN_DIR (existing directory)." >&2
  exit 2
fi

cd "$RUN_DIR"
mkdir -p logs

ENV_SCRIPT="/home/peter/insar-mintpy-workflow/scripts/isce2_topsStack_env.sh"
if [ -f "$ENV_SCRIPT" ]; then
  # shellcheck disable=SC1090
  source "$ENV_SCRIPT"
fi

CHAIN_LOG="logs/auto_chain.log"
PROGRESS_FILE="logs/auto_chain.progress"

echo "[$(date -Is)] Auto-chain start: RUN_DIR=$RUN_DIR START=$START_NUM END=$END_NUM" | tee -a "$CHAIN_LOG"

echo "START_NUM=$START_NUM" > "$PROGRESS_FILE"
echo "END_NUM=$END_NUM" >> "$PROGRESS_FILE"

wait_for_idle() {
  # NOTE: pgrep uses basic regex by default; avoid {2} repetition which can be unreliable.
  while pgrep -f "run_files/run_[0-9][0-9]_" >/dev/null 2>&1; do
    current=$(pgrep -af "run_files/run_[0-9][0-9]_" | head -n 1 || true)
    echo "[$(date -Is)] Waiting: another run_* is active: $current" | tee -a "$CHAIN_LOG"
    sleep 120
  done
}

has_obvious_errors() {
  local logfile="$1"
  # Be strict here: avoid false positives like GDAL's FutureWarning mentioning "exceptions".
  grep -nE "Traceback|^[[:space:]]*ERROR([[:space:]]|:|$)|Exception:|BadZipFile|No such file or directory" "$logfile" >/dev/null 2>&1
}

for n in $(seq -w "$START_NUM" "$END_NUM"); do
  step_glob="run_files/run_${n}_*"
  step_path=$(ls -1 $step_glob 2>/dev/null | head -n 1 || true)
  if [ -z "$step_path" ]; then
    echo "[$(date -Is)] ERROR: missing run file for step $n ($step_glob)" | tee -a "$CHAIN_LOG"
    exit 3
  fi

  # Prereq: run_07 needs overlap XMLs for all dates.
  if [ "$n" = "07" ]; then
    expected=$(ls -1d coreg_secondarys/* 2>/dev/null | wc -l | tr -d ' ')
    iw1=$(find coreg_secondarys -path '*/overlap/IW1_top.xml' -type f 2>/dev/null | wc -l | tr -d ' ')
    iw2=$(find coreg_secondarys -path '*/overlap/IW2_top.xml' -type f 2>/dev/null | wc -l | tr -d ' ')
    iw3=$(find coreg_secondarys -path '*/overlap/IW3_top.xml' -type f 2>/dev/null | wc -l | tr -d ' ')
    if [ "$expected" = "0" ] || [ "$iw1" -ne "$expected" ] || [ "$iw2" -ne "$expected" ] || [ "$iw3" -ne "$expected" ]; then
      echo "[$(date -Is)] Waiting prereq for run_07: overlap XML counts IW1=$iw1 IW2=$iw2 IW3=$iw3 expected=$expected" | tee -a "$CHAIN_LOG"
      # Poll until ready.
      while true; do
        expected=$(ls -1d coreg_secondarys/* 2>/dev/null | wc -l | tr -d ' ')
        iw1=$(find coreg_secondarys -path '*/overlap/IW1_top.xml' -type f 2>/dev/null | wc -l | tr -d ' ')
        iw2=$(find coreg_secondarys -path '*/overlap/IW2_top.xml' -type f 2>/dev/null | wc -l | tr -d ' ')
        iw3=$(find coreg_secondarys -path '*/overlap/IW3_top.xml' -type f 2>/dev/null | wc -l | tr -d ' ')
        if [ "$expected" != "0" ] && [ "$iw1" -eq "$expected" ] && [ "$iw2" -eq "$expected" ] && [ "$iw3" -eq "$expected" ]; then
          echo "[$(date -Is)] Prereq OK for run_07: overlap XML complete ($expected dates)." | tee -a "$CHAIN_LOG"
          break
        fi
        echo "[$(date -Is)] Still waiting prereq for run_07: IW1=$iw1 IW2=$iw2 IW3=$iw3 expected=$expected" | tee -a "$CHAIN_LOG"
        sleep 300
      done
    fi
  fi

  # If this exact step is already running, wait.
  if pgrep -f "${step_path}" >/dev/null 2>&1; then
    echo "[$(date -Is)] Step run_${n} already running; waiting." | tee -a "$CHAIN_LOG"
    wait_for_idle
  fi

  # If we already have a previous log that ended with rc=0 in chain log, we can skip.
  # Minimal skip heuristic: if a marker exists.
  marker="logs/.auto_chain_done_run_${n}"
  if [ -f "$marker" ]; then
    echo "[$(date -Is)] Skipping run_${n} (marker exists)." | tee -a "$CHAIN_LOG"
    continue
  fi

  wait_for_idle

  logfile="logs/run_${n}_$(date +%Y%m%d_%H%M%S).log"
  echo "[$(date -Is)] Launching: $step_path -> $logfile" | tee -a "$CHAIN_LOG"
  echo "RUNNING=run_${n}" >> "$PROGRESS_FILE"

  set +e
  bash "$step_path" >"$logfile" 2>&1
  rc=$?
  set -e

  if [ "$rc" -ne 0 ]; then
    echo "[$(date -Is)] ERROR: run_${n} exited rc=$rc (see $logfile)" | tee -a "$CHAIN_LOG"
    exit "$rc"
  fi

  if has_obvious_errors "$logfile"; then
    echo "[$(date -Is)] ERROR: run_${n} log contains error keywords (see $logfile)" | tee -a "$CHAIN_LOG"
    exit 50
  fi

  touch "$marker"
  echo "[$(date -Is)] OK: run_${n} completed (rc=0)" | tee -a "$CHAIN_LOG"
  echo "DONE=run_${n}" >> "$PROGRESS_FILE"
done

echo "[$(date -Is)] Auto-chain finished OK (run_${START_NUM}..run_${END_NUM})." | tee -a "$CHAIN_LOG"
