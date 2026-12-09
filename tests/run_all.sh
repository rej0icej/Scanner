#!/bin/bash
# Прогон всех симуляций: копия сканера во временную папку, каждая симуляция отдельно, ошибка = Traceback.
set -u
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
cp "$here"/../fonbet_scanner.py "$here"/sim*.py "$tmp"/
cd "$tmp"
python3 -m py_compile fonbet_scanner.py || { echo "FAIL compile"; exit 1; }
bad=0
for f in simtrack2 simtt simtt_nb simlate simfut simsport simcy simprob simpre simahead simdog simquiet; do
  rm -f fonbet*.db state_*.pkl
  out=$(PYTHONPATH=. timeout 300 python3 "$f.py" 2>&1)
  if echo "$out" | grep -q Traceback; then echo "FAIL $f"; echo "$out" | grep -A12 Traceback | head -30; bad=1; else echo "ok   $f"; fi
done
rm -rf "$tmp"
exit $bad
