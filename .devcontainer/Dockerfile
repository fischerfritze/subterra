# ─── SubTerra Development Container ────────────────────────────────────
# Based on FEniCSx so simulations can run locally (QUEUE_CONNECTION=sync).
# Also includes PHP + Node.js for the Laravel + Vue frontend.
#
# In PRODUCTION the architecture is split:
#   - backend container:  PHP + Node (docker/backend/Dockerfile, lightweight)
#   - fenics container:   FEniCSx only  (docker/fenics/Dockerfile, heavy)
# See docker-compose.yml for the production layout.
# ───────────────────────────────────────────────────────────────────────

FROM dolfinx/dolfinx:v0.9.0

# ── PHP 8.1 + extensions ──────────────────────────────────────────────
RUN apt-get update && apt-get install -y \
    software-properties-common \
    && add-apt-repository ppa:ondrej/php -y \
    && apt-get update && apt-get install -y \
    php8.1-cli \
    php8.1-mbstring \
    php8.1-xml \
    php8.1-curl \
    php8.1-sqlite3 \
    php8.1-bcmath \
    php8.1-zip \
    unzip \
    sqlite3 \
    && rm -rf /var/lib/apt/lists/*

# ── Composer ──────────────────────────────────────────────────────────
COPY --from=composer:latest /usr/bin/composer /usr/bin/composer

# ── Node.js 20 ───────────────────────────────────────────────────────
RUN apt-get update && apt-get install -y curl \
    && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y nodejs \
    && rm -rf /var/lib/apt/lists/*

# ── Python dependencies ──────────────────────────────────────────────
WORKDIR /home/SubTerra
COPY requirements.txt /home/SubTerra/requirements.txt
RUN pip install -r requirements.txt

CMD ["/bin/bash"]