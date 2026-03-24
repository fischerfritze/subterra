# SubTerra FEniCSx simulation container
# Used by the Laravel backend to run mesh generation and simulations.
# NOT a long-running service — spawned per job via `docker run`.
FROM dolfinx/dolfinx:v0.9.0

WORKDIR /subterra

# Qt runtime libs needed by PyQt5/xcb in Linux containers.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libegl1 \
    libxkbcommon-x11-0 \
    libxcb-cursor0 \
    libxcb-icccm4 \
    libxcb-image0 \
    libxcb-keysyms1 \
    libxcb-randr0 \
    libxcb-render-util0 \
    libxcb-shape0 \
    libxcb-sync1 \
    libxcb-xfixes0 \
    libxcb-xinerama0 \
    libxrender1 \
    libsm6 \
    libxext6 \
    libfontconfig1 \
    libdbus-1-3 \
    && rm -rf /var/lib/apt/lists/*

# Copy Python simulation code
COPY src/ /subterra/src/
COPY requirements.txt /subterra/requirements.txt

# Install gmsh (Python API) and extra dependencies not in the base image.
# DOLFINx image provides: dolfinx, basix, ufl, ffcx, petsc4py, mpi4py,
# numpy, h5py, matplotlib, sympy.
RUN pip install --no-cache-dir \
    gmsh \
    alive-progress \
    python-box \
    psutil \
    scipy \
    h5py \
    matplotlib \
    PyQt5

# Copy and prepare entrypoint
COPY docker/entrypoint.sh /subterra/entrypoint.sh
RUN chmod +x /subterra/entrypoint.sh

ENTRYPOINT ["/subterra/entrypoint.sh"]
CMD ["python3", "--help"]
