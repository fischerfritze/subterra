# SubTerra FEniCSx simulation container
FROM dolfinx/dolfinx:v0.9.0

WORKDIR /subterra

# Editor for working in the container shell
RUN apt-get update && apt-get install -y --no-install-recommends vim \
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
    pyshp

ENV MPLBACKEND=Agg

# Copy and prepare entrypoint
COPY docker/entrypoint.sh /subterra/entrypoint.sh
RUN chmod +x /subterra/entrypoint.sh

ENTRYPOINT ["/subterra/entrypoint.sh"]
CMD ["python3", "--help"]
