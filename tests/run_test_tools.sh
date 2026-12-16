#!/usr/bin/env bash
cd "$(dirname "$0")/.." || exit 1
export PYTHONUNBUFFERED=1
export PYTHONPATH=src
LOG=tests/test.log

run() { "$@" 2>&1 | tee -a "$LOG"; [ ${PIPESTATUS[0]} -eq 0 ] || exit 1; }

echo "== run $(date '+%F %T') ==" > "$LOG"

echo "== import ==" | tee -a "$LOG"
run python -c "import ph; print('import ok')"

echo "== unit/integration ==" | tee -a "$LOG"
run python tests/test_tools.py || exit 1

echo "== live t2 (нужен ollama и g++) ==" | tee -a "$LOG"
run python -m ph --test t2
