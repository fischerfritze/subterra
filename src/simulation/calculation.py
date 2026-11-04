"""
calculation.py — FEniCSx (DOLFINx) based BTES simulation.

Solves the transient heat-transport equation on a 2D domain using linear
Lagrange elements.  Borehole heat exchangers are modelled as regularised
Gaussian source terms (replacing the legacy ``fenics.PointSource``).

Mesh input: ``temp_mesh.msh`` (gmsh format, read via ``dolfinx.io.gmshio``).
"""

import json
import traceback
from os import makedirs, path

import numpy as np
from alive_progress import alive_bar
from box import Box
from psutil import cpu_percent, virtual_memory

# ── DOLFINx / UFL / PETSc imports ──
import dolfinx
import dolfinx.fem.petsc
import ufl
from dolfinx.io import gmshio
from mpi4py import MPI
from petsc4py import PETSc

from src.simulation import mesh as msh
from src.simulation import powerprofile as pp
from src.simulation.utils.h5py_writer import H5Writer
import src.simulation.utils.paths as _paths
from src.simulation.utils.tools import P_el_values, weighted_parameter
from src.simulation.utils.convert_to_si import run_conversion
import os as _os


# ---------------------------------------------------------------------------
# Progress helper (unchanged)
# ---------------------------------------------------------------------------

def _write_progress(phase, current, total, message=""):
    """Write progress.json into the params directory (= work dir)."""
    progress_file = _os.path.join(_paths.PARAMS_DIR, 'progress.json')
    pct = round(current / total * 100, 1) if total > 0 else 0
    data = {
        'phase': phase,
        'current_step': current,
        'total_steps': total,
        'percent': pct,
        'message': message,
    }
    try:
        tmp = progress_file + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(data, f)
        _os.replace(tmp, progress_file)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Legacy entry point (mesh + simulation in one call)
# ---------------------------------------------------------------------------

def run_calculation():
    """Legacy entry point: runs SI conversion, mesh generation, and simulation."""
    try:
        run_conversion(_paths.PARAMETER_FILE, _paths.PARAMETER_FILE_SI)
        print(f"SI-Konvertierung erfolgreich: {_paths.PARAMETER_FILE_SI}")
    except Exception as e:
        print(f"Fehler bei der SI-Konvertierung: {e}")
        traceback.print_exc()
        exit(1)

    with open(_paths.PARAMETER_FILE_SI, "r") as f:
        params_si = Box(json.load(f))
    with open(_paths.PARAMETER_FILE, "r") as f:
        params = Box(json.load(f))

    msh.generate_mesh(
        mode=tuple(params_si.meshMode),
        x_0=params_si.mesh.xCenter.value,
        y_0=params_si.mesh.yCenter.value,
        distance=params_si.mesh.boreholeDistance.value,
        position_list=getattr(params, "BTES_positions_relative", None)
    )

    return run_simulation(params, params_si)


# ---------------------------------------------------------------------------
# Public simulation entry
# ---------------------------------------------------------------------------

def run_simulation(params: Box = None, params_si: Box = None):
    """Run the DOLFINx simulation using a previously generated mesh.

    Loads mesh and borehole locations from params/temp/.
    If params / params_si are not provided, loads them from the default paths.
    """
    if params is None:
        with open(_paths.PARAMETER_FILE, "r") as f:
            params = Box(json.load(f))
    if params_si is None:
        if not path.exists(_paths.PARAMETER_FILE_SI):
            run_conversion(_paths.PARAMETER_FILE, _paths.PARAMETER_FILE_SI)
        with open(_paths.PARAMETER_FILE_SI, "r") as f:
            params_si = Box(json.load(f))

    return _run_simulation(params, params_si)


# ---------------------------------------------------------------------------
# Helper: build a Gaussian source function for all BHE locations
# ---------------------------------------------------------------------------

def _build_gaussian_source(V, locations_np, sigma):
    """Return a dolfinx.fem.Function representing the sum of normalised
    Gaussians centred at each borehole location.

    The amplitude is set to 1.0; the caller multiplies by *Q* each step.

    Parameters
    ----------
    V : dolfinx.fem.FunctionSpace
        Scalar CG1 space on the simulation mesh.
    locations_np : np.ndarray, shape (n_bhe, 2)
        BHE (x, y) positions.
    sigma : float
        Standard deviation of the Gaussian (≈ mesh fine size).
    """
    source = dolfinx.fem.Function(V)
    x = V.tabulate_dof_coordinates()[:, :2]  # (ndofs, 2)

    vals = np.zeros(x.shape[0], dtype=PETSc.ScalarType)
    two_sigma2 = 2.0 * sigma ** 2
    norm = 1.0 / (2.0 * np.pi * sigma ** 2)  # normalisation in 2D

    for loc in locations_np:
        r2 = (x[:, 0] - loc[0]) ** 2 + (x[:, 1] - loc[1]) ** 2
        vals += norm * np.exp(-r2 / two_sigma2)

    source.x.array[:] = vals
    return source


# ---------------------------------------------------------------------------
# Helper: evaluate T at a point
# ---------------------------------------------------------------------------

def _eval_at_point(mesh, T_func, point_2d):
    """Evaluate *T_func* at a single 2D point.  Returns float."""
    from dolfinx.geometry import bb_tree, compute_collisions_points, \
        compute_colliding_cells
    tree = bb_tree(mesh, mesh.topology.dim)
    pt3d = np.array([[point_2d[0], point_2d[1], 0.0]])
    cell_candidates = compute_collisions_points(tree, pt3d)
    cells = compute_colliding_cells(mesh, cell_candidates, pt3d)
    if len(cells.links(0)) == 0:
        return float('nan')
    return float(T_func.eval(pt3d, cells.links(0)[0])[0])


# Cached BoundingBoxTree for repeated evaluations within one time loop
_cached_tree = None
_cached_mesh_id = None


def _fmt_float_for_path(value: float, precision: int = 3) -> str:
    """Format float into filesystem-friendly token (e.g. 2.0 -> 2p000)."""
    text = f"{float(value):.{precision}f}"
    text = text.replace("-", "m").replace(".", "p")
    return text


def _eval_at_points_batch(mesh, T_func, points_2d):
    """Evaluate *T_func* at multiple 2D points.  Returns 1D np array."""
    global _cached_tree, _cached_mesh_id
    from dolfinx.geometry import bb_tree, compute_collisions_points, \
        compute_colliding_cells

    mesh_id = id(mesh)
    if _cached_tree is None or _cached_mesh_id != mesh_id:
        _cached_tree = bb_tree(mesh, mesh.topology.dim)
        _cached_mesh_id = mesh_id

    pts3d = np.column_stack([points_2d, np.zeros(len(points_2d))])
    results = np.empty(len(points_2d), dtype=np.float64)

    for i in range(len(points_2d)):
        try:
            point = np.ascontiguousarray(pts3d[i:i+1], dtype=np.float64)
            candidates = compute_collisions_points(_cached_tree, point)
            cells = compute_colliding_cells(mesh, candidates, point)
            links = cells.links(0)
            if len(links) == 0:
                results[i] = float('nan')
            else:
                results[i] = T_func.eval(point, links[0])[0]
        except RuntimeError:
            # GJK collision detection can fail for points near mesh boundaries
            results[i] = float('nan')

    return results


def _gather_vertex_field(V_space, T_func):
    """Collect a CG1 field on rank 0 using global DOF numbering.

    Returns (coords, cells, values) on rank 0 and (None, None, None) elsewhere.
    Coordinates, cells and values share one numbering, independent of the
    number of MPI processes.
    """
    mesh = V_space.mesh
    comm = mesh.comm
    index_map = V_space.dofmap.index_map
    n_owned = index_map.size_local
    n_cells = mesh.topology.index_map(mesh.topology.dim).size_local

    coords = V_space.tabulate_dof_coordinates()[:n_owned, :mesh.geometry.dim]
    values = T_func.x.array[:n_owned]
    cells_local = V_space.dofmap.list[:n_cells]
    cells = index_map.local_to_global(
        cells_local.ravel()).reshape(cells_local.shape)

    # Owned DOFs are numbered contiguously per rank, so concatenating in rank
    # order yields the global order.
    gathered = comm.gather((coords, cells, values), root=0)
    if comm.rank != 0:
        return None, None, None
    return tuple(np.concatenate(part) for part in zip(*gathered))


# ---------------------------------------------------------------------------
# Core simulation
# ---------------------------------------------------------------------------

def _run_simulation(params: Box, params_si: Box):
    """DOLFINx implementation of the transient heat-transport solver.

    Fully MPI-parallel: can be launched via
        mpirun -np N python3 -m src.sim_runner --params ...
    All I/O (HDF5, progress, prints) is funnelled to rank 0.
    """

    comm = MPI.COMM_WORLD
    rank = comm.rank

    TEMP_MESH_PATH = path.join(_paths.TEMP_DIR, "temp_mesh.msh")
    mesh_mode = list(params_si.meshMode)
    mode_type = mesh_mode[0]
    mode_param = mesh_mode[1] if len(mesh_mode) > 1 else None
    if mode_type == "list":
        mode_detail = len(getattr(params, "BTES_positions_relative", []))
        if mode_detail == 0:
            mode_detail = len(msh.load_locations())
        mode_label = f"list_{mode_detail}"
    elif mode_param is None:
        mode_label = str(mode_type)
    else:
        mode_label = f"{mode_type}_{mode_param}"

    # Nested result structure:
    # results/<layout>/<years_dt>/<lambda_rhoc>/sim_...h5
    years_value = int(params.time.simulationYears.value)
    dt_hours_value = float(params.time.timeStepHours.value)
    layout_folder = mode_label
    time_folder = f"y{years_value}_dt{_fmt_float_for_path(dt_hours_value, precision=1)}h"
    lambda_folder = f"lambda_{_fmt_float_for_path(params_si.ground.thermalConductivity.value, precision=3)}"
    rhoc_folder = f"rhoc_{_fmt_float_for_path(params_si.ground.heatCapacityDensity.value, precision=0)}"

    base_folder = path.join(
        _paths.RESULTS_DIR,
        layout_folder,
        time_folder,
        lambda_folder,
        rhoc_folder,
    )
    if rank == 0:
        makedirs(base_folder, exist_ok=True)
    comm.Barrier()

    if rank == 0:
        print(f"Starting simulation with parameters from {_paths.PARAMETER_FILE_SI}")
        print(f"MPI parallel: {comm.size} process(es)")
        _write_progress('simulation', 0, 1, 'Simulation wird vorbereitet...')

    # ------------------------------------------------------------------
    # Load borehole locations
    # ------------------------------------------------------------------
    locations_raw = msh.load_locations()
    locations_np = np.array(locations_raw, dtype=np.float64)  # (n_bhe, 2)
    n_EWS = len(locations_raw)

    # ------------------------------------------------------------------
    # Power profile
    # ------------------------------------------------------------------
    powerprofile, eta, Q_out, Q_in = pp.multiple_powerprofile(
        A=params_si.power.coefficientA.value,
        B=params_si.power.coefficientB.value,
        years=params.time.simulationYears.value
    )

    # ------------------------------------------------------------------
    # Load mesh from .msh file
    # ------------------------------------------------------------------
    if not path.exists(TEMP_MESH_PATH):
        raise FileNotFoundError(
            f"Mesh file not found: {TEMP_MESH_PATH}. "
            "Run mesh generation first (python -m src.mesh_runner)."
        )

    mesh, cell_tags, facet_tags = gmshio.read_from_msh(
        TEMP_MESH_PATH, MPI.COMM_WORLD, gdim=2
    )

    #############################
    ### Create FEniCSx objects ##
    #############################

    # Scalar function space (CG1)
    V_space = dolfinx.fem.functionspace(mesh, ("Lagrange", 1))

    # ------------------------------------------------------------------
    # Boundary condition: T = T_0 on "Boundary" (Physical tag 1)
    # ------------------------------------------------------------------
    T_0 = PETSc.ScalarType(params_si.ground.temperature.value)

    boundary_facets = facet_tags.find(1)  # tag 1 = "Boundary"
    boundary_dofs = dolfinx.fem.locate_dofs_topological(
        V_space, mesh.topology.dim - 1, boundary_facets
    )
    bc = dolfinx.fem.dirichletbc(T_0, boundary_dofs, V_space)

    # ------------------------------------------------------------------
    # Initial condition: T = T_0 everywhere
    # ------------------------------------------------------------------
    T_n = dolfinx.fem.Function(V_space, name="T_n")
    T_n.x.array[:] = float(T_0)

    # Trial / test
    T_trial = ufl.TrialFunction(V_space)
    v_test = ufl.TestFunction(V_space)

    # Solution function
    T = dolfinx.fem.Function(V_space, name="T")

    # Normal vector (for boundary flux integrals)
    n_vector = ufl.FacetNormal(mesh)

    #########################
    ### Material parameters #
    #########################

    try:
        num_cells = mesh.topology.index_map(mesh.topology.dim).size_local
        local_max_h = mesh.h(mesh.topology.dim, np.arange(
            num_cells, dtype=np.int32)).max() if num_cells > 0 else 0.0
        max_distance = comm.allreduce(local_max_h, op=MPI.MAX)
        max_velocity = max(params_si.groundwater.velocityX.value,
                           params_si.groundwater.velocityY.value)

        if params_si.ground.porosity.value != 0.0:
            thermalConductivity, heatCapacityDensity = weighted_parameter(
                model=params_si.ground.modelType.value,
                ground_parameter=[
                    params_si.ground.thermalConductivity.value,
                    params_si.ground.heatCapacityDensity.value
                ],
                fluid_parameter=[
                    params_si.groundwater.thermalConductivity.value,
                    params_si.groundwater.density.value *
                    params_si.groundwater.specificHeat.value
                ],
                porosity=params_si.ground.porosity.value
            )
        else:
            thermalConductivity = params_si.ground.thermalConductivity.value
            heatCapacityDensity = params_si.ground.heatCapacityDensity.value

        # Diffusion coefficient: a = λ / (ρc)
        diffusionCoefficient = thermalConductivity / heatCapacityDensity
        dt = params_si.time.timeStepHours.value

        # ── Bilinear form ──
        # Mass + diffusion (always present)
        a_form = (
            T_trial * v_test * ufl.dx
            + dt * diffusionCoefficient
            * ufl.dot(ufl.grad(T_trial), ufl.grad(v_test)) * ufl.dx
        )

        if params_si.enableConvection is True:
            convCoeff = (
                params_si.ground.porosity.value
                * params_si.groundwater.density.value
                * params_si.groundwater.specificHeat.value
                / params_si.ground.heatCapacityDensity.value
            )
            v_vec = ufl.as_vector([
                dolfinx.fem.Constant(mesh, PETSc.ScalarType(
                    params_si.groundwater.velocityX.value)),
                dolfinx.fem.Constant(mesh, PETSc.ScalarType(
                    params_si.groundwater.velocityY.value)),
            ])
            a_form += dt * convCoeff * ufl.div(
                v_vec * T_trial) * v_test * ufl.dx

            peclet_number = max_velocity * max_distance / diffusionCoefficient
            if peclet_number > 2.0:
                raise RuntimeWarning(
                    f"peclet_number_max = {peclet_number:.2f}\n"
                    "Warning: calculation numerically unstable")
            if rank == 0:
                print(f"peclet_number_max = {peclet_number:.2f}")

        else:
            neumann_number = diffusionCoefficient * dt / (max_distance ** 2)
            if rank == 0:
                print(f"Ne_max = {neumann_number:.2f}")

    except ValueError as e:
        if rank == 0:
            print(f"Value error:\n {e}")
            traceback.print_exc()
        exit(1)
    except RuntimeWarning as e:
        if rank == 0:
            print(f"Numerical issue for ground parameters:\n {e}")
            traceback.print_exc()
        exit(1)
    except Exception as e:
        if rank == 0:
            print(f"Unexpected exception:\n {e}")
            traceback.print_exc()
        exit(1)

    # ------------------------------------------------------------------
    # Gaussian source function for BHE point sources
    # ------------------------------------------------------------------
    sigma = float(params_si.mesh.meshFine.value) * 1.0  # ≈ mesh fine size
    source_shape = _build_gaussian_source(V_space, locations_np, sigma)

    # ------------------------------------------------------------------
    # Assemble LHS matrix (constant over time)
    # ------------------------------------------------------------------
    a_compiled = dolfinx.fem.form(a_form)
    A = dolfinx.fem.petsc.assemble_matrix(a_compiled, bcs=[bc])
    A.assemble()

    # ------------------------------------------------------------------
    # PETSc KSP solver (LU / MUMPS for parallel)
    # ------------------------------------------------------------------
    solver = PETSc.KSP().create(mesh.comm)
    solver.setOperators(A)
    solver.setType(PETSc.KSP.Type.PREONLY)
    pc = solver.getPC()
    if comm.size > 1:
        pc.setType(PETSc.PC.Type.LU)
        pc.setFactorSolverType("mumps")
    else:
        pc.setType(PETSc.PC.Type.LU)

    # ------------------------------------------------------------------
    # Time loop
    # ------------------------------------------------------------------
    time_steps = int(params_si.time.simulationYears.value / dt)

    # HDF5 writer — only rank 0 writes
    writer = None
    if rank == 0:
        writer = H5Writer(
            path=f"{base_folder}/sim_{params.time.simulationYears.value}years.h5",
            n_EWS=n_EWS, compression="lzf", flush_every=365
        )

    # Reusable PETSc vector for RHS
    b_vec = dolfinx.fem.petsc.create_vector(dolfinx.fem.form(
        T_n * v_test * ufl.dx))

    # Context manager for alive_bar (only rank 0 shows progress)
    _bar_ctx = alive_bar(time_steps, title='SubTerra is running', bar='smooth') \
        if rank == 0 else None

    def _enter_bar():
        if _bar_ctx is not None:
            return _bar_ctx.__enter__()
        return None

    def _exit_bar():
        if _bar_ctx is not None:
            _bar_ctx.__exit__(None, None, None)

    bar = _enter_bar()

    try:
        time_step = 1
        total_flux = 0.0
        E_probe_sum = 0.0
        last_progress_pct = -5

        while time_step <= time_steps:
            if rank == 0:
                cpu = cpu_percent(interval=0.0)
                ram = virtual_memory().percent
                if bar is not None:
                    bar.text(f'(CPU: {cpu:.1f}%, RAM: {ram:.1f}%)')

                current_pct = int(time_step / time_steps * 100)
                if time_step == 1 or current_pct >= last_progress_pct + 5 or time_step == time_steps:
                    _write_progress(
                        'simulation', time_step, time_steps,
                        f'Schritt {time_step}/{time_steps} — CPU: {cpu:.0f}%, RAM: {ram:.0f}%'
                    )
                    last_progress_pct = current_pct

            Q_dict = powerprofile.get(time_step)
            if not Q_dict:
                raise ValueError(
                    f"No powerprofile entry for time step {time_step}")

            Q = Q_dict * dt / heatCapacityDensity

            # ── Build RHS: M * T_n + dt * Q * source_shape ──
            # L = T_n * v_test * dx + Q * source_shape * v_test * dx
            L_form = dolfinx.fem.form(
                T_n * v_test * ufl.dx
                + dolfinx.fem.Constant(mesh, PETSc.ScalarType(Q))
                * source_shape * v_test * ufl.dx
            )

            with b_vec.localForm() as b_local:
                b_local.set(0.0)
            dolfinx.fem.petsc.assemble_vector(b_vec, L_form)
            dolfinx.fem.petsc.apply_lifting(b_vec, [a_compiled], bcs=[[bc]])
            b_vec.ghostUpdate(
                addv=PETSc.InsertMode.ADD_VALUES,
                mode=PETSc.ScatterMode.REVERSE)
            dolfinx.fem.petsc.set_bc(b_vec, [bc])

            # ── Solve ──
            solver.solve(b_vec, T.x.petsc_vec)
            T.x.scatter_forward()

            # ── Boundary flux (local sum → allreduce) ──
            flux_form = dolfinx.fem.form(
                -thermalConductivity
                * ufl.dot(ufl.grad(T), n_vector) * ufl.ds
            )
            flux_boundary_local = dolfinx.fem.assemble_scalar(flux_form)
            flux_boundary = comm.allreduce(flux_boundary_local, op=MPI.SUM)

            # ── Per-BHE temperature evaluation (parallel-safe) ──
            r_EWS = params_si.power.pipeRadius.value
            Temp_EWS_row = np.empty(n_EWS, dtype=np.float32)
            W_el_row = np.empty(n_EWS, dtype=np.float32)

            # Build array of 4 evaluation points per BHE
            eval_pts = []
            for i in range(n_EWS):
                x, y = locations_np[i]
                eval_pts.extend([
                    [x - r_EWS, y],
                    [x + r_EWS, y],
                    [x, y - r_EWS],
                    [x, y + r_EWS],
                ])
            eval_pts = np.array(eval_pts, dtype=np.float64)
            T_vals_local = _eval_at_points_batch(mesh, T, eval_pts)
            # Gather results across ranks: replace NaN with large sentinel,
            # take minimum (= the rank that actually found the cell), then
            # restore NaN.
            _sentinel = 1.0e30
            T_vals_send = np.where(np.isnan(T_vals_local), _sentinel, T_vals_local)
            T_vals_global = np.empty_like(T_vals_send)
            comm.Allreduce(T_vals_send, T_vals_global, op=MPI.MIN)
            T_vals = np.where(T_vals_global >= _sentinel - 1.0, np.nan, T_vals_global)

            for i in range(n_EWS):
                T_EWS = float(np.nanmean(T_vals[4*i:4*i+4]))
                Temp_EWS_row[i] = T_EWS
                W_el_row[i] = P_el_values(
                    Q=Q_dict,
                    T=T_EWS,
                    T_H=params_si.temperatureHot.value,
                    delta_t=dt,
                    gamma=params_si.power.efficiency.value
                )

            # ── Energy balance (local assembly → allreduce) ──
            E_T_n_form = dolfinx.fem.form(
                dolfinx.fem.Constant(mesh, PETSc.ScalarType(heatCapacityDensity))
                * T_n * ufl.dx
            )
            E_T_form = dolfinx.fem.form(
                dolfinx.fem.Constant(mesh, PETSc.ScalarType(heatCapacityDensity))
                * T * ufl.dx
            )
            E_ground_i_local = (
                dolfinx.fem.assemble_scalar(E_T_n_form)
                - dolfinx.fem.assemble_scalar(E_T_form)
            )
            E_ground_i = comm.allreduce(E_ground_i_local, op=MPI.SUM)
            E_flux_i = -dt * flux_boundary
            E_probe_i = dt * Q_dict * n_EWS
            error_i = E_ground_i + E_flux_i + E_probe_i

            # ── Save to HDF5 (rank 0 only) ──
            if rank == 0 and writer is not None:
                writer.append_step(
                    day=time_step,
                    error=error_i / (3600.0 * 1000.0),
                    E_probe=E_probe_i / (3600.0 * 1000.0),
                    E_flux=E_flux_i / (3600.0 * 1000.0),
                    Delta_E=E_ground_i / (3600.0 * 1000.0),
                    E_inout=(E_ground_i + E_probe_i) / (3600.0 * 1000.0),
                    Q_probe=np.nan,
                    E_storage=np.nan,
                    W_el_row=W_el_row,
                    Temp_EWS_row=Temp_EWS_row
                )

            # ── Update T_n for next time step ──
            T_n.x.array[:] = T.x.array[:]

            total_flux += E_flux_i
            E_probe_sum += E_probe_i

            # ── Snapshots (gathered on all ranks, written by rank 0) ──
            if time_step in [365 * 1, 365 * 10, 365 * 20, 365 * 30, 365 * 40]:
                coords, cells, values = _gather_vertex_field(V_space, T)
                if rank == 0 and writer is not None:
                    t_between = time_step / 365.0
                    writer.add_vertex_snapshot_full(
                        name=f"T_vertex_{t_between:.1f}a",
                        coords=coords,
                        cells=cells,
                        values=values
                    )

            time_step += 1
            if bar is not None:
                bar()

    finally:
        _exit_bar()

    if rank == 0 and writer is not None:
        writer.close()
        _write_progress('simulation', time_steps, time_steps, 'Simulation abgeschlossen.')
        print("Calculation finished.")
