#!/usr/bin/env bash
set -euo pipefail

# Verbose starter for the next step after downloading Bogotá DESC path69 SLC ZIPs.
#
# What it does (safe-by-default):
#   1) Confirms the stack looks complete (no *.part)
#   2) Builds/uses a subset list (last 24 acquisitions by default)
#   3) Creates a local ISCE2 working folder under work/
#   4) Downloads/stitches a DEM for the AOI
#   5) Generates ISCE2 TOPS stack run_files (NO processing executed yet)
#
# After this script, you will manually run the generated run_files in order.

PROJECT_DIR="/home/peter/insar-mintpy-workflow"
ROOT_NAS="/mnt/nas-jii-anh/Documentos/224-2024/Insar"
STACK_DIR="$ROOT_NAS/sentinel1_slc/bogota/desc_path69"

# AOI bbox (SNWE): "South North West East"
# ISCE2 dem.py (SRTM stitch) requires *integer* bbox values.
# This padded integer bbox covers Bogotá and avoids dem.py parsing errors.
BBOX_SNWE="4 6 -75 -73"

# How many acquisitions to use for a first smoke test.
SUBSET_COUNT="${1:-24}"

# DEM input path.
# You can pass either:
#   A) an ISCE2-ready DEM base file (e.g. demLat_...dem.wgs84 with a matching .xml)
#   B) any GDAL-readable DEM raster (e.g. .img, .tif), which we'll reproject/crop to WGS84
#      and convert into ISCE2-ready format in $RUN_DIR/DEM.
#
# IMPORTANT: We do NOT auto-download SRTM here because the legacy LP DAAC URLs
# currently return 404 in this environment AND failed downloads can end up
# echoing credentials into logs.
DEM_INPUT_OVERRIDE="${2:-}"

WORK_BASE="$PROJECT_DIR/work/isce2/bogota_desc69"
RUN_DIR="$WORK_BASE/topsStack_subset_last${SUBSET_COUNT}"

# ISCE2 contrib topsStack scripts (cloned into external/isce2-src)
TOPS_STACK_PARENT="$PROJECT_DIR/external/isce2-src/contrib/stack"
STACK_SENTINEL="$TOPS_STACK_PARENT/topsStack/stackSentinel.py"

log() { echo -e "\n=== $* ==="; }

log "0) Preconditions"
echo "- Stack directory: $STACK_DIR"
echo "- Working directory: $RUN_DIR"
echo "- BBOX (SNWE): $BBOX_SNWE"
echo "- Subset acquisitions: $SUBSET_COUNT"

echo

echo "Checking that downloader is not running..."
if ps -eo cmd | grep -E 'asf_download_slc\.py|download_colombia_slc\.sh' | grep -v grep >/dev/null; then
  echo "ERROR: downloader processes still running. Stop them before processing."
  exit 2
fi

echo "Checking for incomplete downloads (*.part)..."
PARTS=$(find "$STACK_DIR" -maxdepth 1 -type f -name '*.part' 2>/dev/null | wc -l || true)
if [ "$PARTS" != "0" ]; then
  echo "ERROR: found $PARTS .part files in stack dir. Wait for completion."
  exit 3
fi

echo "OK: no .part files detected."

log "1) Ensure ISCE2 environment exists"
# We use a dedicated env because ISCE2 typically does not support newest Python.
if ! /home/peter/miniconda3/bin/conda env list | awk '{print $1}' | grep -qx insar-isce2; then
  echo "ISCE2 env not found. Creating it from config/environment.isce2.yml ..."
  cd "$PROJECT_DIR"
  /home/peter/miniconda3/bin/conda env create -f config/environment.isce2.yml
else
  echo "OK: conda env insar-isce2 exists."
fi

echo "Sanity-check ISCE2 import..."
/home/peter/miniconda3/bin/conda run -n insar-isce2 python -c "import isce, isceobj; print('ISCE2 import OK')"

log "2) Ensure topsStack contrib scripts are available"
if [ ! -f "$STACK_SENTINEL" ]; then
  echo "topsStack scripts not found at: $STACK_SENTINEL"
  echo "Expected the ISCE2 source clone at: $PROJECT_DIR/external/isce2-src"
  echo
  echo "Run this once:"
  echo "  cd $PROJECT_DIR/external"
  echo "  git clone --depth 1 https://github.com/isce-framework/isce2.git isce2-src"
  exit 4
fi

echo "OK: found stackSentinel.py at: $STACK_SENTINEL"

log "3) Prepare file lists (already safe, no processing)"
cd "$PROJECT_DIR"
bash scripts/prepare_isce2_stack.sh "$STACK_DIR" "$WORK_BASE" "$SUBSET_COUNT" >/dev/null

ALL_LIST="$WORK_BASE/slc_zips_all.txt"
SUBSET_LIST="$WORK_BASE/slc_zips_subset_last${SUBSET_COUNT}.txt"

echo "All acquisitions list:   $ALL_LIST"
echo "Subset acquisitions list:$SUBSET_LIST"

echo "Extracting YYYYMMDD dates from subset list for stackSentinel.py -i ..."
DATES_CSV=$(sed -E 's#.*/##' "$SUBSET_LIST" | sed -E 's/.*_(20[0-9]{6})T.*/\1/' | paste -sd, -)
if [ -z "${DATES_CSV}" ]; then
  echo "ERROR: could not extract dates from subset list."
  exit 5
fi

# Pick a reference date (median) to reduce temporal baseline issues.
REF_N=$(echo "$DATES_CSV" | tr ',' '\n' | wc -l | tr -d ' ')
REF_IDX=$(( (REF_N + 1) / 2 ))
REFDATE=$(echo "$DATES_CSV" | tr ',' '\n' | sort | sed -n "${REF_IDX}p")
echo "Reference date (YYYYMMDD): $REFDATE"

log "4) Create local run directory + DEM/orbit/aux folders"
mkdir -p "$RUN_DIR" "$RUN_DIR/DEM" "$RUN_DIR/Orbits" "$RUN_DIR/Aux"

# ISCE2's topsStack orbit fetcher currently writes into "$WORK_DIR/orbits/..." (lowercase)
# even when the orbit directory is passed as "$WORK_DIR/Orbits".
# Make them equivalent to prevent "orbit was not found" downstream.
if [ ! -e "$RUN_DIR/orbits" ]; then
  ln -s "$RUN_DIR/Orbits" "$RUN_DIR/orbits"
fi

echo "We need a WGS84 DEM covering the bbox."
echo "Auto-downloading SRTM is disabled here (LP DAAC URLs returning 404 + risk of leaking credentials in logs)."

DEM_WGS84=""
if [ -z "${DEM_INPUT_OVERRIDE}" ]; then
  echo
  echo "ACTION REQUIRED: Provide a DEM path and re-run."
  echo
  echo "Example (if you already have a DEM in ISCE format):"
  echo "  bash scripts/start_isce2_bogota_desc69.sh 24 /path/to/dem.dem.wgs84"
  echo
  echo "If you have a GDAL-readable DEM (e.g. ArcGIS .img / GeoTIFF), we'll convert it automatically:"
  echo "  bash scripts/start_isce2_bogota_desc69.sh 24 /path/to/dem_magna_colombia_bogota_12m.img"
  exit 6
fi

if [ ! -f "$DEM_INPUT_OVERRIDE" ]; then
  echo "ERROR: DEM path does not exist: $DEM_INPUT_OVERRIDE"
  exit 7
fi

# If the user provided an ISCE-ready DEM base file, it should have a .xml sidecar.
if [ -f "${DEM_INPUT_OVERRIDE}.xml" ]; then
  DEM_WGS84="$DEM_INPUT_OVERRIDE"
  echo "Using ISCE2-ready DEM: $DEM_WGS84"
else
  echo "Converting source DEM into ISCE2-ready .dem.wgs84 (WGS84 geographic) ..."
  DEM_WGS84=$(bash "$PROJECT_DIR/scripts/prepare_dem_for_isce2.sh" "$DEM_INPUT_OVERRIDE" "$BBOX_SNWE" "$RUN_DIR/DEM")
  if [ -z "$DEM_WGS84" ] || [ ! -f "$DEM_WGS84" ] || [ ! -f "$DEM_WGS84.xml" ]; then
    echo "ERROR: DEM conversion failed; expected output + .xml sidecar." >&2
    exit 8
  fi
  echo "DEM ready: $DEM_WGS84"
fi

# Optional: AUX_CAL for early S1A IPF versions.
AUX_CAL_URL="https://sar-mpc.eu/download/ca97845e-1314-4817-91d8-f39afbeff74d/"
AUX_CAL_ZIP="$RUN_DIR/Aux/S1A_AUX_CAL_V20140908T000000_G20190626T100201.SAFE.zip"
if [ ! -f "$AUX_CAL_ZIP" ]; then
  echo "Downloading optional AUX_CAL (recommended for pre-2015 data)..."
  echo "-> $AUX_CAL_ZIP"
  # curl is usually available; if not, user can download manually.
  if command -v curl >/dev/null; then
    curl -L "$AUX_CAL_URL" -o "$AUX_CAL_ZIP" || true
  else
    echo "curl not found. You can download manually from:" 
    echo "  $AUX_CAL_URL"
  fi
else
  echo "AUX_CAL already present."
fi

log "5) Generate ISCE2 topsStack run_files (no processing yet)"
echo "This step only writes configuration + run scripts into $RUN_DIR/configs and $RUN_DIR/run_files."
echo "It does NOT run ISCE processing. You will execute run_files in order afterwards."

export PYTHONPATH="$TOPS_STACK_PARENT:${PYTHONPATH:-}"

# stackSentinel relies on helper scripts like fetchOrbit.py being on PATH.
export PATH="/home/peter/miniconda3/envs/insar-isce2/share/isce2/topsStack:${PATH}"

# Preflight: Copernicus Dataspace auth is required for automatic orbit download.
# fetchOrbit.py reads credentials from ~/.netrc for host "dataspace.copernicus.eu".
if [ ! -f "$HOME/.netrc" ] || ! grep -qE '^[[:space:]]*machine[[:space:]]+dataspace\.copernicus\.eu([[:space:]]+|$)' "$HOME/.netrc"; then
  echo
  echo "ERROR: Missing Copernicus Dataspace credentials for orbit download."
  echo "Create a ~/.netrc entry (permissions 600) like:"
  echo "  machine dataspace.copernicus.eu login YOUR_EMAIL password YOUR_PASSWORD"
  echo "  chmod 600 ~/.netrc"
  echo
  echo "Then re-run this script."
  exit 9
fi

/home/peter/miniconda3/bin/conda run -n insar-isce2 python "$STACK_SENTINEL" \
  -s "$STACK_DIR" \
  -o "$RUN_DIR/Orbits" \
  -a "$RUN_DIR/Aux" \
  -d "$DEM_WGS84" \
  -w "$RUN_DIR" \
  -b "$BBOX_SNWE" \
  -W interferogram \
  -C NESD \
  -u snaphu \
  -i "$DATES_CSV" \
  -m "$REFDATE"

chmod +x "$RUN_DIR"/run_files/run_* || true

echo
log "DONE: What you should see now"
echo "- $RUN_DIR/configs/    (ISCE configuration files)"
echo "- $RUN_DIR/run_files/  (shell scripts run_01..., run_02..., ...)"

echo
log "NEXT: How to actually run processing"
echo "1) Go into the run directory:"
echo "   cd $RUN_DIR"
echo "2) Load the ISCE2 topsStack environment (required so run_files can find SentinelWrapper.py):"
echo "   source $PROJECT_DIR/scripts/isce2_topsStack_env.sh"
echo "3) Run the scripts in order (start with run_01):"
echo "   ls -1 run_files/run_*"
echo "   bash run_files/run_01_*"
echo "   bash run_files/run_02_*"
echo "   ..."
echo

echo "Tip: start with run_01 only and verify it completes before continuing."
