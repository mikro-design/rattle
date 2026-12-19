#!/usr/bin/env python3
"""Run the RV32IMC architectural tests against an explicit EmbSim source tree."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from encoding import validate

TESTS = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=os.getenv("EMBSIM_SRC"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    src = args.source
    if not src:
        cli = shutil.which(os.getenv("EMBSIM", "embsim"))
        if cli and (Path(cli).resolve().parent.parent.name == "target"):
            src = Path(cli).resolve().parents[2]
    if not src or not (src / "crates/embsim-rv32/Cargo.toml").is_file():
        parser.error("set EMBSIM_SRC or supply --source with the EmbSim checkout")
    src = src.resolve()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    result = out / "isa.json"
    result.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp)
        cargo = ['[package]', 'name="rattle-imc-tests"', 'version="0.1.0"',
                 'edition="2021"', '[[bin]]', 'name="imc"',
                 'path=' + json.dumps(str(TESTS / "imc.rs")), '[dependencies]']
        for name in ("embsim-core", "embsim-rv32"):
            path = json.dumps(str(src / "crates" / name))
            cargo.append(name + "={path=" + path + "}")
        (project / "Cargo.toml").write_text("\n".join(cargo) + "\n")
        subprocess.run(["cargo", "build", "--release", "--offline", "--target-dir",
                        out / "target"], cwd=project, check=True)
    proc = subprocess.run([out / "target/release/imc"], text=True, capture_output=True)
    if proc.stderr:
        print(proc.stderr, end="")
    source_hash = hashlib.sha256()
    for path in sorted((src / "crates").glob("embsim-*/src/**/*.rs")):
        source_hash.update(str(path.relative_to(src)).encode() + b"\0")
        source_hash.update(path.read_bytes())
    data = {"embsim_source_sha256": source_hash.hexdigest(),
            "suite_sha256": hashlib.sha256((TESTS / "imc.rs").read_bytes()).hexdigest(),
            "instructions": {}, "classes": {}, "failures": {}, "samples": {}}
    if (src / ".git").exists():
        data["embsim_rev"] = subprocess.check_output(
            ["git", "-C", src, "rev-parse", "HEAD"], text=True).strip()
    for line in proc.stdout.splitlines():
        key, name, count = line.split()
        data[key][name] = int(count)
    if len(data["samples"]) == 75:
        data["object_audit"] = validate(data["samples"])
    data["passed"] = (proc.returncode == 0 and not data["failures"] and
                      len(data["instructions"]) == 75 and "object_audit" in data and
                      sum(data["classes"].values()) == 65536)
    result.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    print(len(data["instructions"]), "mnemonics,", sum(data["instructions"].values()),
          "execution checks,", sum(data["classes"].values()), "halfwords,", result)
    if not data["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
