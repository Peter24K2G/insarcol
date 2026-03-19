#!/usr/bin/env bash
set -euo pipefail

# Prepare an ISCE2-compatible DEM from an arbitrary GDAL-readable raster.
#
# Output format:
#   - ENVI raster named like: demLat_N04_N06_Lon_W075_W073.dem.wgs84
#   - Sidecars generated:
#       * .hdr (ENVI header)
#       * .vrt (GDAL VRT)
#       * .xml (ISCE2 metadata via gdal2isce_xml)
#
# Usage:
#   bash scripts/prepare_dem_for_isce2.sh <input_dem> "<S N W E>" <output_dir>
# Example:
#   bash scripts/prepare_dem_for_isce2.sh /path/to/dem.img "4 6 -75 -73" work/isce2/bogota_desc69/DEM

if [ "$#" -lt 3 ]; then
  echo "Usage: $0 <input_dem> \"<S N W E>\" <output_dir>" >&2
  exit 2
fi

IN_DEM="$1"
BBOX_SNWE="$2"
OUT_DIR="$3"

if [ ! -f "$IN_DEM" ]; then
  echo "ERROR: input DEM not found: $IN_DEM" >&2
  exit 3
fi

read -r S N W E <<<"$BBOX_SNWE"
if [ -z "${S:-}" ] || [ -z "${N:-}" ] || [ -z "${W:-}" ] || [ -z "${E:-}" ]; then
  echo "ERROR: bbox must be 4 numbers: 'S N W E'" >&2
  exit 4
fi

mkdir -p "$OUT_DIR"

log() {
  echo "$*" >&2
}

CONDA_EXE="${INSARCOL_CONDA_EXE:-conda}"
ENV_MINTPY="${INSARCOL_ENV_MINTPY:-insar-mintpy}"
ENV_ISCE2="${INSARCOL_ENV_ISCE2:-insar-isce2}"

if ! command -v "$CONDA_EXE" >/dev/null 2>&1; then
  echo "ERROR: conda executable not found: $CONDA_EXE" >&2
  echo "Install Miniconda/Mambaforge or set INSARCOL_CONDA_EXE=/path/to/conda" >&2
  exit 5
fi

format_lat() {
  local v="$1"
  if [ "$v" -lt 0 ]; then
    printf "S%02d" $(( -v ))
  else
    printf "N%02d" "$v"
  fi
}

format_lon() {
  local v="$1"
  if [ "$v" -lt 0 ]; then
    printf "W%03d" $(( -v ))
  else
    printf "E%03d" "$v"
  fi
}

LAT_MIN=$(format_lat "$S")
LAT_MAX=$(format_lat "$N")
LON_MIN=$(format_lon "$W")
LON_MAX=$(format_lon "$E")

OUT_BASE="$OUT_DIR/demLat_${LAT_MIN}_${LAT_MAX}_Lon_${LON_MIN}_${LON_MAX}.dem.wgs84"

if [ -f "$OUT_BASE" ] && [ -f "$OUT_BASE.xml" ]; then
  echo "$OUT_BASE"
  exit 0
fi

log "Preparing ISCE2 DEM"
log "- Input:  $IN_DEM"
log "- BBOX:   S=$S N=$N W=$W E=$E"
log "- Output: $OUT_BASE"

if [ ! -f "$OUT_BASE" ]; then
  # 1) Reproject + crop to EPSG:4326 into ENVI format
  #    NOTE: do NOT use -srcnodata 0 because 0m elevation can be valid.
  "$CONDA_EXE" run -n "$ENV_MINTPY" gdalwarp \
    -of ENVI \
    -t_srs EPSG:4326 \
    -te "$W" "$S" "$E" "$N" \
    -te_srs EPSG:4326 \
    -r bilinear \
    -ot Int16 \
    -dstnodata -32768 \
    "$IN_DEM" "$OUT_BASE" 1>&2
else
  log "Output DEM already exists; regenerating sidecars if needed."
fi

# 2) Generate VRT (used by some GDAL workflows; also convenient for inspection)
if [ ! -f "$OUT_BASE.vrt" ]; then
  "$CONDA_EXE" run -n "$ENV_MINTPY" gdal_translate -of VRT "$OUT_BASE" "$OUT_BASE.vrt" >/dev/null
fi

# 3) Create ISCE2 XML metadata sidecar
#    Use the VRT input so geotransform is guaranteed to be present.
"$CONDA_EXE" run -n "$ENV_ISCE2" python -c "from isce.applications.gdal2isce_xml import gdal2isce_xml; gdal2isce_xml(r\"$OUT_BASE.vrt\")" 1>&2

# Only emit the DEM base path on stdout (for callers using command substitution).
echo "$OUT_BASE"
