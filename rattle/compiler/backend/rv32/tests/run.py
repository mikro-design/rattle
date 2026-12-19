#!/usr/bin/env python3
"""Bare-metal EmbSim regression tests. Keep all binaries on failure."""
import filecmp
import argparse
import itertools
import json
import os
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
import tempfile

TESTS = Path(__file__).resolve().parent
BACKEND = TESTS.parent
ROOT = BACKEND.parents[3]
sys.path.insert(0, str(BACKEND))
from codegen import M_OPS
from elf import PREFIX, digest, inspect
from mir import Error
from operators import coverage, generate

BUDGET = BACKEND / "budget/src/lib.rt"
FLAGS = ["-march=rv32imc", "-mabi=ilp32", "-mno-relax"]


def run(*args, status=0):
    p = subprocess.run(args, cwd=WORK, text=True, capture_output=True)
    if p.returncode != status:
        raise RuntimeError(f"{args} returned {p.returncode}, expected {status}\n{p.stdout}{p.stderr}")
    return p.stdout + p.stderr


def build(file, out, *args, status=0):
    return run(DRIVER, "build", file, "--out", out, *args, status=status)


def negative_tests():
    dest = WORK / "bad"
    src = WORK / "src"
    src.mkdir()
    shutil.copytree(BUDGET.parents[1] / "specs", WORK / "specs")
    file = src / "lib.rt"
    original = BUDGET.read_text()
    file.write_text(original)
    build(file, dest)
    for text, status, reason in [
        (original.replace("cost <=", "cost <"), 3, "ensures"),
        (original.replace("available < reserve", "false"), 3, "underflow"),
        ("pub fn f(x:u32) -> u32 ensures { result ≡ x + 1 } { x }", 3, "ensures"),
        ("pub fn f(x:u32,y:u32)->u32 { x/y }", 3, "nonzero"),
        ("pub fn f(x:u32)->u32 { x+1 }", 3, "overflow"),
        ("pub fn f(x:u32)->u8 { x as u8 }", 3, "overflow"),
        ("pub fn f(x:u32)->u32 { x<<32 }", 3, "shift-width"),
        ("fn g(x:u32)->u32 requires { 0 < x } { x } pub fn f()->u32 { g(0) }", 3, "requires"),
        ("pub fn f()->usize { 4294967296 }", 2, "fit"),
        ("pub fn f()->i64 { 0 }", 2, "i64"),
        ("pub fn f(x:u32)->u32 { f(x) }", 2, "recurs"),
        ("pub fn f(x:&u32)->u32 { *x }", 2, "unsupported"),
    ]:
        file.write_text(text)
        message = build(file, dest, status=status)
        assert reason in message, message
        assert not list(dest.iterdir()), "stale artifact"
    for arg, status in [("--board=unknown-target", 2), ("--board=invalid-target", 2),
                        ("--target=rv32i", 2), ("--abi=lp64", 2),
                        ("--require=rv-refinement", 3), ("-Oenergy", 5)]:
        build(BUDGET, dest, arg, status=status)
    file.write_text("pub fn f(x:u32)->u32 requires { x ≢ 0 } { 5/x }")
    build(file, dest)
    print("Source, proof, target and stale output tests passed", flush=True)


def link(name, *objects, measure=()):
    # Leave space for the ELF headers in the first page of the test RAM.
    run(PREFIX + "ld", "-melf32lriscv", "--no-relax", "-e", "_start",
        "-Ttext=0x80001000", "-o", name, "start.o", *objects)
    options = ["--cov-export=" + name + ".cov"] if measure else ["--fast"]
    log = run(EMBSIM, "./" + name, "--isa=rv32imc", "--strict",
              "--mem-region=0x80000000:0x200000:RAM", "--no-gdb-server",
              "--run", *options, "--max-steps=20000000", "--timeout=30")
    # EmbSim also returns host status 0 for a breakpoint.
    if not any(line.endswith("Halted: exit: 0") for line in log.splitlines()):
        raise RuntimeError(f"{name} did not exit cleanly\n{log}")
    if measure:
        COVERAGE[name] = coverage(WORK / name, [WORK / obj for obj in measure])
        if COVERAGE[name]["missing_addresses"]:
            raise RuntimeError(f"{name} missed {COVERAGE[name]['missing_addresses']}")
    return digest((WORK / name).read_bytes())


def execute():
    run(PREFIX + "as", *FLAGS, "-o", "start.o", TESTS / "start.S")
    build(TESTS / "abi.rt", "abi", "-Os")
    build(TESTS / "abi.rt", "abi-speed", "-O3")
    build(BUDGET, "budget", "-Os")
    build(BUDGET, "repeat", "-Os")
    for path in (WORK / "budget").iterdir():
        assert filecmp.cmp(path, WORK / "repeat" / path.name, shallow=False), path
    build(BUDGET, "speed", "-O3")
    run(PREFIX + "as", *FLAGS, "-o", "reference.o", TESTS / "reference.S")
    reference = inspect(WORK / "reference.o")[1]["fits_budget"][1]
    assert reference.hex() == "3337b5000d8d3306d6023335c500598d134515008280"
    bad = WORK / "forbidden.o"
    bad.write_bytes((WORK / "reference.o").read_bytes().replace(reference, b"\x73\x10\x00\x30" + reference[4:]))
    try:
        inspect(bad)
    except Error as exc:
        assert "fits_budget+0x0" in str(exc), exc
    else:
        raise AssertionError("CSR instruction passed portable audit")
    # Use the same generated caller with C functions of the same signatures.
    weak = ["--weaken-symbol=" + name for name in ("zero", "one", "eight", "nine", "twelve")]
    run(PREFIX + "objcopy", *weak, "abi/abi.o", "weak.o")
    cflags = [*FLAGS, "-Os", "-ffreestanding", "-fno-builtin", "-Ibudget", "-Iabi",
              "-I" + str(TESTS)]
    clang = os.environ.get("CLANG", "clang")
    for kind, cc in [("gcc", [PREFIX + "gcc"]), ("clang", [clang, "--target=riscv32-unknown-elf"])]:
        for unit in ("harness", "callee"):
            run(*cc, *cflags, "-c", TESTS / (unit + ".c"), "-o", unit + ".o")
        for label, obj in [("reference", "reference.o"), ("Os", "budget/lib.o"),
                           ("O3", "speed/lib.o")]:
            abi = "abi-speed/abi.o" if label == "O3" else "abi/abi.o"
            measure = [obj, abi] if kind == "gcc" and label != "reference" else []
            sha = link(kind + label, "harness.o", obj, abi, measure=measure)
            print(f"{kind} {label} passed 100010 cases and ABI checks, ELF sha256 {sha}", flush=True)
        link(kind + "reverse", "harness.o", "budget/lib.o", "weak.o", "callee.o")
        print(kind + " reverse ABI checks passed", flush=True)


def operators():
    count, names = generate(WORK)
    run(PREFIX + "as", *FLAGS, "-o", "vectors.o", "vectors.s")
    for option in ("Os", "O3"):
        out = "operators" + option
        build(TESTS / "operators.rt", out, "-" + option)
        obj = out + "/operators.o"
        assert set(inspect(WORK / obj)[1]) == set(names)
        link("scalar" + option, "vectors.o", obj, measure=[obj])
        print(f"{len(names)} generated {option} functions passed {count} pairs each", flush=True)


def arithmetic():
    # All eight M instructions, including hardware-defined exceptional values,
    # vs Python integers. No reliance on the C compiler's division semantics.
    mask = 0xffffffff
    seed = 0x32c0ffee
    rng = random.Random(seed)
    edge = [0, 1, 2, 0x80000000, 0x7fffffff, 0xffffffff, 0xfffffffe]
    pairs = list(itertools.product(edge, repeat=2))
    pairs += [(rng.getrandbits(32), rng.getrandbits(32)) for _ in range(10000)]
    with (WORK / "oracle.bin").open("wb") as file:
        for a, b in pairs:
            x, y = (v if v < 2**31 else v - 2**32 for v in (a, b))
            q = abs(x) // abs(y) * (-1 if x*y < 0 else 1) if y else -1
            results = [a*b, x*y >> 32, x*b >> 32, a*b >> 32, q, a//b if b else mask,
                       x-q*y, a%b if b else a]
            file.write(struct.pack("<10I", a, b, *(v & mask for v in results)))
    asm = ['.section .rodata', '.balign 4', 'pairs: .incbin "oracle.bin"', 'end:',
           '.text', '.global test', 'test:', 'la t0,pairs', 'la t1,end', '1:',
           'lw a1,0(t0)', 'lw a2,4(t0)']
    for i, op in enumerate(M_OPS):
        asm += [f"li a0,{i+1}", f"{op} a3,a1,a2", f"lw a4,{8+i*4}(t0)", "bne a3,a4,2f"]
    asm += ['addi t0,t0,40', 'bne t0,t1,1b', 'li a0,0', '2: ret']
    (WORK / "ops.s").write_text("\n".join(asm) + "\n")
    run(PREFIX + "as", *FLAGS, "-o", "ops.o", "ops.s")
    link("ops", "ops.o")
    print(f"8 M instructions passed {len(pairs)} pairs each, seed {seed:#x}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, help="write compiler coverage JSON")
    parser.add_argument("--compiler", type=Path, default=ROOT / "rattle-rv",
                        help="repository or packaged rattle-rv executable")
    args = parser.parse_args()
    DRIVER = args.compiler.resolve(strict=True)
    if args.report:
        args.report.unlink(missing_ok=True)
    COVERAGE = {}
    simulator = shutil.which(os.environ.get("EMBSIM", "embsim"))
    if not simulator:
        sys.exit("Install embsim on PATH or set EMBSIM to the executable path.")
    EMBSIM = str(Path(simulator).resolve())
    WORK = Path(tempfile.mkdtemp(prefix="rattle-rv-test-"))
    print(run(EMBSIM, "--version").splitlines()[0], flush=True)
    print("Workspace", WORK, flush=True)
    try:
        execute()
        operators()
        arithmetic()
        negative_tests()
        used = sorted({op for report in COVERAGE.values() for op in report["instructions"]})
        print(f"Executed {len(used)} distinct mnemonics in Rattle-generated code", flush=True)
        if args.report:
            report = dict(embsim_sha256=digest(Path(EMBSIM).read_bytes()),
                          instructions=used, images=COVERAGE)
            args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    except Exception:
        print(f"Reproduction files kept in {WORK}", file=sys.stderr)
        raise
    shutil.rmtree(WORK)
