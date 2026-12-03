#!/usr/bin/env bash
set -e

python scanner.py &

uvicorn api:app --host 0.0.0.0 --port 8000 &

exec streamlit run dashboard.py --server.address 0.0.0.0 --server.port ${PORT:-10000}
