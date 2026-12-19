#!/bin/bash
# Exercise the archive outside the checkout with no external compiler or Python on PATH.
set -euo pipefail
archive=$1
work=$(mktemp -d)
tar -xzf "$archive" -C "$work"
cd "$work/$(basename "$archive" .tar.gz)"
export PATH=/usr/bin:/bin
./rattle-rv --version
for opt in Os O3; do
    ./rattle-rv build example/budget/src/lib.rt --target rv32imc --abi ilp32 \
        "-$opt" --require mir --out "$opt"
    ./bin/riscv-none-elf-readelf -h "$opt/lib.o" | grep -q 'RISC-V'
    ./bin/riscv-none-elf-objdump -d "$opt/lib.o"
    ./python/bin/python3 -EsB - "$opt" <<'PY'
import hashlib, json, pathlib, sys
out = pathlib.Path(sys.argv[1])
data = json.loads((out / "manifest.json").read_text())
assert data["target"] == "rv32imc" and data["abi"] == "ilp32"
assert data["optimization"] == "-" + sys.argv[1]
assert data["functions"]["fits_budget"]["mir_checked"]
assert data["functions"]["fits_budget"]["size"] == 22
for name, digest in data["artifacts"].items():
    assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest
PY
done
sed 's/cost <=/cost </' example/budget/src/lib.rt > example/budget/src/invalid.rt
status=0
./rattle-rv build example/budget/src/invalid.rt --out Os >negative.log 2>&1 || status=$?
cat negative.log
test "$status" = 3
grep -q ensures negative.log
test ! -e Os/manifest.json
