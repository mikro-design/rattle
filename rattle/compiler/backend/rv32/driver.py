"""Build a single scalar Rattle module or check its linked firmware image."""
import argparse
import json
from pathlib import Path
import re
import sys
import tempfile

from codegen import assembly, header
from elf import audit, board_profile, digest, inspect, tool
from mir import ANTT, HERE, RATTLE, Error, frontend, functions
from proof import prove

UPSTREAM = "3237c1496bb7566637d2bacf51c67d8c984d4e56"
FLAGS = ["-march=rv32imc", "-mabi=ilp32", "-mno-relax"]


def revision():
    files = [*HERE.glob("*.py"), HERE / "src/Lib.antt", HERE / "core.rt",
             HERE / "antt-project.json", *(RATTLE / "reference/src").rglob("*.antt")]
    return digest(b"".join(str(p.relative_to(RATTLE)).encode() + b"\0" + p.read_bytes()
                           for p in sorted(files)))


def location(source, offset):
    return f"{source.count(chr(10), 0, offset)+1}:{offset-source.rfind(chr(10), 0, offset)}"


def preflight(source):
    # The reference accepts some attributes without implementing them. Reject
    # target selection, proof overrides and platform code before name lookup.
    for match in re.finditer(r"//[^\n]*|#\s*!?\s*\[[^\]]*\]|\b(?:unsafe|extern|asm|"
                             r"u64|i64|u128|i128|f32|f64|dyn|async|static|struct|enum|impl|"
                             r"trait|mod|const|loop|while|for|macro_rules)\b|\b\w+!(?!=)|(?::|->)\s*[&*\[]", source):
        token = match[0]
        if not token.startswith("//") and token not in ("#[total]", "#[never_panics]"):
            raise Error(f"{location(source, match.start())}: unsupported RV32 construct {token}")


def compile_module(args, work):
    if args.source.suffix != ".rt":
        raise Error("expected a plain .rt module")
    if args.target != "rv32imc" or args.abi != "ilp32":
        raise Error("only --target rv32imc --abi ilp32 is supported")
    profile = board_profile(args.board)
    if args.require == "rv-refinement":
        raise Error("RV32 machine refinement is unavailable", 3)
    if args.opt == "energy":
        raise Error("no calibrated energy profile", 5)

    source = args.source.read_bytes()
    text = source.decode()
    preflight(text)
    try:
        raw = frontend(source, work)
        module = functions(raw)
    except Error as exc:
        pos = re.search(r"\bfn\s+", text)
        span = location(text, pos.start()) if pos else "1:1"
        raise Error(f"{span}: {exc}", exc.status) from exc
    specs = args.source.parent.parent / "specs/Lib.antt"
    spec_data = None
    if any("specs." in clause for f in module.values() for _, clause in f.contracts):
        if not specs.is_file():
            raise Error(f"missing specification {specs}", 3)
        spec_data = specs.read_bytes()
    try:
        proof = prove(module, spec_data, work)
    except Error as exc:
        # Associate failed generated theorems with their source item.
        match = re.search(r"`f(\d+)-", str(exc))
        if match:
            name = module[int(match[1])].name
            pos = re.search(rf"\bfn\s+{name}\b", text)
            if pos:
                raise Error(f"{location(text, pos.start())}: {name}: {exc}", exc.status) from exc
        raise

    stem = args.source.stem
    asm, obj = work / (stem + ".s"), work / (stem + ".o")
    asm.write_text(assembly(module, args.opt == "3"))
    tool("as", *FLAGS, "-o", obj, asm)
    _, symbols, _, description = inspect(obj)
    if symbols.keys() != {f.name for f in module.values()}:
        raise Error("object symbol set differs from MIR", 4)
    files = {"obj": obj, "asm": asm}
    for kind, suffix, content in (("header", ".h", header(module)),
                                  ("mir", ".mir", raw), ("proof", ".antt", proof)):
        files[kind] = work / (stem + suffix)
        files[kind].write_text(content)
    coverage = {}
    for f in module.values():
        pos = re.search(rf"\bfn\s+{f.name}\b", text)
        coverage[f.name] = {
            "id": f.id, "source": location(text, pos.start()) if pos else None,
            "exported": f.external, "contracts": f.contracts, "goals": f.goals,
            "calls": sorted(module[i].name for i in f.calls),
            "frame_bytes": f.frame, "section": ".text." + f.name,
            "size": len(symbols[f.name][1]), "sha256": digest(symbols[f.name][1]),
            "mir_checked": True, "binary_tested": "unavailable",
            "rv_refinement": "unavailable", "stack_bound": "unknown",
            "energy_status": "unavailable",
        }
    manifest = {
        "schema": 1, "upstream": UPSTREAM, "compiler_sha256": revision(),
        "checker": "RV32 scalar MIR verification conditions / AnTT",
        "checker_sha256": digest(ANTT.read_bytes()), "axioms": [],
        "upstream_verdict": "unavailable", "diagnostics": [], "test_seeds": [],
        "sdk": None, "linker_script": None, "external_objects": [],
        "source": args.source.name, "source_sha256": digest(source),
        "mir_sha256": digest(raw.encode()), "obligations_sha256": digest(proof.encode()),
        "specs_sha256": digest(spec_data) if spec_data is not None else None,
        "target": args.target, "abi": args.abi, "board": args.board,
        "board_profile": profile,
        "pointer_bits": 32, "stack_align": 16, "endianness": "little",
        "assembler": tool("as", "--version").splitlines()[0], "flags": FLAGS,
        "optimization": "-O" + args.opt, "elf": description, "object": obj.name,
        "functions": coverage, "artifacts": {
            path.name: digest(path.read_bytes()) for kind, path in files.items() if kind in args.emit
        },
    }
    files["manifest"] = work / "manifest.json"
    files["manifest"].write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
    return files


def build(args):
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    # Only invalidate files belonging to an earlier build. In particular
    # --out must never unlink a user's spec or a hand-written assembly file.
    manifest = out / "manifest.json"
    if manifest.exists():
        old = json.loads(manifest.read_text())
        if old.get("schema") != 1 or old.get("target") != "rv32imc":
            raise Error("output directory contains an unrelated manifest")
        manifest.unlink()
        for name, sha in old["artifacts"].items():
            path = out / name
            if (Path(name).name == name and path.is_file() and not path.is_symlink()
                    and digest(path.read_bytes()) == sha):
                path.unlink()
    args.emit = set(args.emit.split(","))
    if not args.emit <= {"obj", "asm", "header", "manifest", "mir", "proof"}:
        raise Error("unknown artifact in --emit")
    with tempfile.TemporaryDirectory(dir=out) as folder:
        files = compile_module(args, Path(folder).resolve())
        for kind, path in files.items():
            if kind == "proof" and kind in args.emit and (out / path.name).exists():
                raise Error(f"refusing to replace existing proof source {out / path.name}")
        for kind, path in files.items():
            if kind in args.emit:
                path.replace(out / path.name)
    print(f"{args.source}: scalar MIR obligations passed, RV32 refinement unavailable")


def main():
    parser = argparse.ArgumentParser(prog="rattle-rv")
    parser.add_argument("--version", action="version", version="rattle-rv 0.1.0-rc.1")
    commands = parser.add_subparsers(dest="command", required=True)
    b = commands.add_parser("build")
    b.add_argument("source", type=Path)
    b.add_argument("--target", default="rv32imc")
    b.add_argument("--abi", default="ilp32")
    b.add_argument("--board", default="generic")
    b.add_argument("--require", choices=["mir", "rv-refinement"], default="mir")
    b.add_argument("-O", dest="opt", choices=["s", "3", "energy"], default="s")
    b.add_argument("--emit", default="obj,header,asm,manifest")
    b.add_argument("--out", type=Path, default=Path("build/rv32"))
    a = commands.add_parser("audit")
    a.add_argument("image", type=Path)
    a.add_argument("--bin", type=Path)
    a.add_argument("--hex", type=Path)
    a.add_argument("--vmem32", type=Path)
    a.add_argument("--manifest", required=True, type=Path)
    a.add_argument("--map", required=True, type=Path)
    a.add_argument("--board", required=True)
    args = parser.parse_args()
    try:
        if args.command == "build":
            build(args)
        else:
            print(json.dumps(audit(args.image, args.manifest, args.map,
                                   args.bin, args.hex, args.vmem32, args.board), indent=2, sort_keys=True))
    except Error as exc:
        print(f"{getattr(args, 'source', 'rattle-rv')}:{exc}", file=sys.stderr)
        return exc.status
    except (OSError, ValueError, KeyError, RecursionError, TypeError) as exc:
        print(f"rattle-rv: {exc}", file=sys.stderr)
        return 4 if args.command == "audit" else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
