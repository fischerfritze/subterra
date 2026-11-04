"""
sim_runner.py — Standalone simulation program.

Loads a previously generated mesh from params/temp/ and runs the
DOLFINx (FEniCSx) simulation. Requires mesh_runner.py to have been executed first.

Usage:
    python -m src.sim_runner
    python -m src.sim_runner --params path/to/parameter.json
"""

import argparse
import json
import os
import traceback

from box import Box
from mpi4py import MPI

from src.simulation import calculation
from src.simulation.utils.convert_to_si import run_conversion
from src.simulation.utils.paths import (
    PARAMETER_FILE,
    PARAMETER_FILE_SI,
    RESULTS_DIR as DEFAULT_RESULTS_DIR,
)

_rank = MPI.COMM_WORLD.rank


def _print0(*args, **kwargs):
    """Print only on MPI rank 0."""
    if _rank == 0:
        print(*args, **kwargs)


def run_simulation(parameter_file: str = PARAMETER_FILE,
                   parameter_file_si: str = None):
    """Run SI conversion (if needed) and FEniCS simulation.
    
    Expects mesh files and locations.json to already exist in temp/.
    
    Args:
        parameter_file: Path to the input parameter.json.
        parameter_file_si: Path to write/read the SI-converted parameters.
                           Defaults to parameter_si.json next to parameter_file.
    """
    # Derive parameter paths from selected input file
    param_dir = os.path.dirname(os.path.abspath(parameter_file))
    if parameter_file_si is None:
        parameter_file_si = os.path.join(param_dir, 'parameter_si.json')

    temp_dir = os.path.join(param_dir, 'temp')
    # Always write simulation outputs to the internal project results structure.
    # This keeps outputs centralized under /subterra/results in Docker, even when
    # parameters are loaded from e.g. /subterra/updates/parameter.json.
    results_dir = DEFAULT_RESULTS_DIR
    os.makedirs(results_dir, exist_ok=True)

    # Patch module-level paths for this run
    import src.simulation.utils.paths as paths_mod
    import src.simulation.mesh as msh
    paths_mod.PARAMETER_FILE = parameter_file
    paths_mod.PARAMETER_FILE_SI = parameter_file_si
    paths_mod.TEMP_DIR = temp_dir
    paths_mod.RESULTS_DIR = results_dir
    msh.LOCATIONS_FILE = os.path.join(temp_dir, 'locations.json')

    # Step 1: SI-conversion (rank 0 only, all ranks read the same file afterwards)
    error = None
    if _rank == 0:
        try:
            run_conversion(parameter_file, parameter_file_si)
            print(f"SI-Konvertierung erfolgreich: {parameter_file_si}")
        except Exception as e:
            print(f"Fehler bei der SI-Konvertierung: {e}")
            traceback.print_exc()
            error = str(e)
    error = MPI.COMM_WORLD.bcast(error, root=0)
    if error is not None:
        raise RuntimeError(f"SI-Konvertierung fehlgeschlagen: {error}")

    # Step 2: Load parameters
    with open(parameter_file_si, "r") as f:
        params_si = Box(json.load(f))
    with open(parameter_file, "r") as f:
        params = Box(json.load(f))

    # Step 3: Run simulation (mesh must already exist)
    calculation.run_simulation(params, params_si)

    _print0("Simulation complete.")


def main():
    parser = argparse.ArgumentParser(
        description="SubTerra Simulation Runner — runs DOLFINx simulation with pre-generated mesh"
    )
    parser.add_argument(
        "--params",
        type=str,
        default=PARAMETER_FILE,
        help=f"Path to parameter.json (default: {PARAMETER_FILE})"
    )
    args = parser.parse_args()

    run_simulation(parameter_file=args.params)


if __name__ == "__main__":
    main()
