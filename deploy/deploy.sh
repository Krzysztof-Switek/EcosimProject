#!/usr/bin/env bash
# Update the app on the server from git and restart it.
# Run as the ecosim user in /srv/ecosim/app (sudo is used only for the restart).
set -euo pipefail
cd /srv/ecosim/app

git pull --ff-only

# uv and the Python it installs live under /srv/ecosim, not in a home
# directory: the service can't read homes (ProtectHome in ecosim.service).
export UV_PYTHON_INSTALL_DIR=/srv/ecosim/python
UV="${UV:-$(command -v uv || echo /srv/ecosim/bin/uv)}"

# Backend: Python env with the app's dependencies, maps included (rasterio).
[ -d .venv ] || "$UV" venv --python 3.12 .venv
"$UV" pip install --python .venv/bin/python -e "backend[spatial]"

# Frontend: static build served by nginx.
(cd frontend && npm ci --no-audit --no-fund && npm run build)

# Data folders of the accounts (shared + one per account; the service can't create them).
(set -a; . /etc/ecosim/ecosim.env; set +a; PYTHONPATH=backend .venv/bin/python -m ecosim.cli auth folders)

sudo systemctl restart ecosim
for _ in $(seq 1 30); do
  curl -fsS http://127.0.0.1:8000/health >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS http://127.0.0.1:8000/health && echo " -- API up"
