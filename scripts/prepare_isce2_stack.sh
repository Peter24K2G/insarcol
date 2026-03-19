#!/usr/bin/env bash
set -euo pipefail

# Prepare an ISCE2 (topsStack) working directory from a folder of Sentinel-1 SLC .zip files.
#
# This script is intentionally *safe*: it does not unzip or start ISCE processing.
# It only:
#   1) checks that downloads are complete (no .part files)
#   2) inventories the stack
#   3) writes file lists (all zips + an optional small subset for a quick smoke test)
#
# Usage:
#   scripts/prepare_isce2_stack.sh /path/to/stack_zip_dir work/isce2/my_stack [subset_count]
#
# Example:
#   scripts/prepare_isce2_stack.sh \
#     /mnt/nas-jii-anh/Documentos/224-2024/Insar/sentinel1_slc/bogota/desc_path69 \
#     work/isce2/bogota_desc69 24

STACK_DIR=${1:?"STACK_DIR (folder with *.zip) is required"}
WORK_DIR=${2:?"WORK_DIR is required"}
SUBSET_COUNT=${3:-24}

mkdir -p "$WORK_DIR"

REPORT="$WORK_DIR/prepare_report.txt"
ALL_LIST="$WORK_DIR/slc_zips_all.txt"
SUBSET_LIST="$WORK_DIR/slc_zips_subset_last${SUBSET_COUNT}.txt"

{
  echo "== ISCE2 prep report =="
  echo "time: $(date)"
  echo "stack_dir: $STACK_DIR"
  echo "work_dir:  $WORK_DIR"
  echo

  echo "[1/4] Checking for unfinished downloads (*.part)..."
  # Use find (not glob) so we can keep it efficient and avoid huge expansions.
  PARTS=$(find "$STACK_DIR" -maxdepth 1 -type f -name '*.part' 2>/dev/null | wc -l || true)
  echo "part_files: $PARTS"
  if [ "$PARTS" != "0" ]; then
    echo "ERROR: Found .part files. Downloads are not complete yet."
    echo "       Finish downloads or remove incomplete files before processing."
    exit 2
  fi
  echo "OK: No .part files detected."
  echo

  echo "[2/4] Building sorted list of SLC zip files..."
  # Sort by acquisition date, not lexicographic filename order.
  # Product names contain one or more tokens like _YYYYMMDDT.... We use the first match.
  find "$STACK_DIR" -maxdepth 1 -type f -name '*.zip' 2>/dev/null \
    | awk 'BEGIN{IGNORECASE=0}
           {
             base=$0
             if (match(base, /_(20[0-9]{6})T/, a)) {
               print a[1]"\t"base
             }
           }' \
    | sort -k1,1 \
    | cut -f2- > "$ALL_LIST"
  TOTAL=$(wc -l < "$ALL_LIST" | tr -d ' ')
  echo "zip_count: $TOTAL"
  if [ "$TOTAL" -lt 2 ]; then
    echo "ERROR: Need at least 2 SLCs for interferometry." 
    exit 3
  fi
  echo "wrote: $ALL_LIST"
  echo

  echo "[3/4] Writing a small subset list for a fast smoke test (last N acquisitions)..."
  if [ "$SUBSET_COUNT" -gt 0 ]; then
    tail -n "$SUBSET_COUNT" "$ALL_LIST" > "$SUBSET_LIST" || true
    SUB=$(wc -l < "$SUBSET_LIST" | tr -d ' ')
    echo "subset_count: $SUB (requested $SUBSET_COUNT)"
    echo "wrote: $SUBSET_LIST"
  else
    echo "subset_count: 0 (disabled)"
  fi
  echo

  echo "[4/4] Next step (manual): install ISCE2 env + decide processing strategy"
  echo "- Install ISCE2 env (recommended separate env):"
  echo "    conda env create -f config/environment.isce2.yml"
  echo "    conda activate insar-isce2"
  echo "- Then run ISCE2 topsStack in $WORK_DIR (we will generate that run config next)."
  echo
  echo "Notes:"
  echo "- Your stack may be very large; processing usually runs faster on local disk (not NAS)."
  echo "- A good practice is to do a quick smoke test with $SUBSET_LIST first."
} | tee "$REPORT"
