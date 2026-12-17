#!/usr/bin/env bash
# ФТ1-инвариант: мост HarnessRunner (без модели и живых тулов).
cd "$(dirname "$0")/.."

count_before=$(ls -d /tmp/tocr-sbx-* 2>/dev/null | wc -l)

python tests/test_tocr.py

# инвариант ФT8: тесты не оставляют песочниц
count_after=$(ls -d /tmp/tocr-sbx-* 2>/dev/null | wc -l)
if [ "$count_after" -gt "$count_before" ]; then
    echo "[FAIL] sandbox leak: $count_before -> $count_after"
    exit 1
fi
echo "[PASS] no sandbox leak"
