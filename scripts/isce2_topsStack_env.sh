#!/bin/bash
export TOPS_DIR="/home/promerol/miniconda3/envs/insar-isce2/share/isce2/topsStack"
export PATH="$TOPS_DIR:$CONDA_PREFIX/bin:$PATH"
export PYTHONPATH="$(dirname $TOPS_DIR):$PYTHONPATH"
