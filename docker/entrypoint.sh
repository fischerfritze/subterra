#!/bin/bash
set -e

# ─── SubTerra FEniCSx Container Entrypoint ────────────────────────────
#
# With docker compose, params/ and results/ are mounted directly.
#
# For one-off runs a job directory can be mounted at /subterra/work:
#   docker run --rm -v /path/to/job:/subterra/work subterra-fenics ...
#
# Symlinks are created so paths.py can find everything:
#   /subterra/params  -> /subterra/work
#   /subterra/results -> /subterra/work/results

WORK_DIR="/subterra/work"
if [ ! -d "$WORK_DIR" ]; then
    exec "$@"
fi

# Symlink params directory
rm -rf /subterra/params
ln -sf "$WORK_DIR" /subterra/params

# Symlink results directory
mkdir -p "$WORK_DIR/results"
rm -rf /subterra/results
ln -sf "$WORK_DIR/results" /subterra/results

# Ensure temp directory exists
mkdir -p "$WORK_DIR/temp"

exec "$@"
