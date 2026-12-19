#!/usr/bin/env python3
"""Check that an archived SDK report cannot cover altered linked inputs."""
import json
from pathlib import Path
import struct
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from elf import audit, inspect
from mir import Error


def rejected(why, *args):
    try:
        audit(*args)
    except Error as e:
        if e.status == 4 and why in str(e):
            return
        raise
    raise AssertionError(f"expected {why}")


def test(folder, tmp):
    app = folder / "rattle_budget.elf"
    manifest = folder / "rv/manifest.json"
    mapfile = app.with_suffix(".map")
    audit(app, manifest, mapfile)
    elf, symbols, _, _ = inspect(app, True)
    addr, code, idx = symbols["fits_budget"]
    section = elf.get_section(idx)
    start = section["sh_offset"] + addr - section["sh_addr"]
    data = bytearray(app.read_bytes())
    changed = tmp / "changed.elf"
    data[start + 2] ^= 0x10  # Change an operand in the initial sltu.
    changed.write_bytes(data)
    rejected("linked bytes differ", changed, manifest, mapfile)
    data[start:start+len(code)] = code
    load = [i for i, segment in enumerate(elf.iter_segments()) if segment["p_type"] == "PT_LOAD"]
    offset = elf["e_phoff"] + load[-1] * elf["e_phentsize"] + 8
    struct.pack_into("<I", data, offset, 0x400000)
    changed.write_bytes(data)
    rejected("address window", changed, manifest, mapfile)
    layout = json.loads(manifest.read_text())
    layout["pointer_bits"] = 64
    stale = tmp / "manifest.json"
    stale.write_text(json.dumps(layout))
    rejected("target mismatch", app, stale, mapfile)
    payload = tmp / "broken.bin"
    payload.write_bytes(app.with_suffix(".bin").read_bytes()[:-1])
    rejected("BIN differs", app, manifest, mapfile, payload)
    print("Linked code, address window, manifest and payload mutations rejected")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(sys.argv[1]), Path(tmp))
