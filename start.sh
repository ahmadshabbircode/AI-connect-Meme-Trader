#!/usr/bin/env bash
set -e

python scanner.py &

exec uvicorn api:app --host 0.0.0.0 --port ${PORT:-10000}
