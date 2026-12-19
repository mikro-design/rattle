# Bare-metal RV32IMC

`rattle-rv` compiles one plain Rattle module into a soft-float ILP32 ELF32
object and C header. The first working example is [fits_budget](budget/src/lib.rt).
It compares a reserve plus a 16-by-16-bit product against an available budget.
The comparison remains correct when the mathematical sum needs 33 bits.

This is an experimental scalar backend. The SDK supplies startup, traps, the
linker script and the rest of the firmware. The self-hosted Rattle driver and
the upstream executable proof remain x86-64 only.

## Run a prebuilt package

The experimental `rattle-rv` bundles for Linux x86-64 and macOS 12+ (Apple
Silicon and Intel) include AnTT, Python, pyelftools and RISC-V binutils.
Extract the archive and run from the resulting folder.

```sh
./rattle-rv build example/budget/src/lib.rt --target rv32imc --abi ilp32 \
  --require mir -Os --out build
```

The [CI workflow](../../../../.github/workflows/rv32.yml) builds each
package on its host architecture. It checks the reference frontend and
instruction encodings, then extracts the archive and compiles the budget
example with both optimization levels. A changed comparison must fail its
contract and leave no stale manifest. The macOS preview is not notarized.

[package.py](tools/package.py) assembles the archives from CPython 3.12,
xPack 15.2.0-1 and the native AnTT executable. [fetch.py](tools/fetch.py)
verifies the pinned SHA-256 digests. The optional [cross-build
script](tools/build-macos-host.sh) uses cargo-zigbuild 0.25.1, Zig 0.14.1
and the system allocator. The release workflow builds natively.

## Build from the repository root

Use Linux x86-64, rustup, Python 3.10 or newer and GNU RISC-V binutils.
The host build uses the repository's pinned Rust nightly and Cargo lockfile.
The first build on this workstation took 4 min 26 s with peak RSS of 7.1 GiB.
The full self-hosting bootstrap is independent of this path.

```sh
rv=rattle/compiler/backend/rv32
python3 -m venv rattle/build/rv-venv
. rattle/build/rv-venv/bin/activate
python3 -m pip install -r "$rv/requirements.txt"
"$rv/bootstrap.sh"
export PATH=/opt/xpack-riscv/15.2.0-1/bin:$PATH  # or your cross-toolchain
export CROSS_COMPILE=riscv-none-elf-
./rattle-rv build "$rv/budget/src/lib.rt" --target rv32imc --abi ilp32 -Os \
  --require mir --emit obj,header,asm,manifest,mir,proof \
  --out rattle/build/rv32/budget
```

Use a dedicated output directory. The default outputs are `lib.o`, `lib.h`,
`lib.s` and `manifest.json` for `lib.rt`. The optional `lib.mir` and `lib.antt`
show the frontend result and generated proof obligations. The manifest binds
the source, specs, checker, compiler, MIR and object by digest. A new build
invalidates the prior manifest before compiling. Keep separate directories
for separate builds. The default board is `generic`. For a named target, point
`RATTLE_BOARD_PROFILE` at a local JSON file with `name`, `address_bits`,
`flash_size`, `sram_start` and `sram_size`. Use integer byte sizes and
zero-based flash. Pass the same `--board NAME` to build and audit. The
manifest pins the profile. The linked image audit accepts startup code
using Zicsr, Zifencei and the Zba, Zbb and Zbs bit manipulation extensions.
The generated object still has to pass the RV32IMC-only check.

The generated header gives this C signature, with names added for clarity.

```c
uint32_t fits_budget(uint32_t available, uint32_t reserve,
                     uint16_t count, uint16_t unit);
```

Compile the C caller with the same ABI and link the object directly with
`--no-relax`. A C caller must satisfy any Rattle preconditions. This example
has none. The function only compares integers and provides no physical
brownout guarantee.

## Verification scope

The port uses the actual AnTT [reference frontend](../../../reference/README.md),
a minimal [intrinsic module](core.rt) and the existing MIR type checker.
[The adapter](src/Lib.antt) sets the architecture before compiling either
crate. It exports typed functions, parameter names and clauses. The normal
form reader is specific to upstream commit
`3237c1496bb7566637d2bacf51c67d8c984d4e56`.

[mir.py](mir.py) promotes nonescaping scalar storage, follows structured block
exits and splits paths at branches. [proof.py](proof.py) generates path
obligations for arithmetic bounds, shifts, casts, calls and contracts. Signed
integers use a natural-number offset. Results without a supported formula
are conservatively quantified over the entire result range. AnTT checks the
generated declarations with `--no-cache`. An unsupported or unproved
obligation fails the build. The budget spec uses [natural numbers](budget/specs/Lib.antt).
The maximum product is 4,294,836,225. Six obligations cover the three
return paths, the product bound and both bounds of the subtraction.

`--require mir` and `mir_checked` refer to **this scalar MIR checker**.
The translation to obligations is trusted. It has no formal equivalence
proof to Rattle's full program logic. The reference frontend omits checks
including borrowing, moves and mutability, and the frontend evaluation can
reuse AnTT's trusted cache. See the upstream [threat model](../../../docs/THREAT_MODEL.md).
Only compile trusted source. The upstream verdict is unavailable. The build
does not claim binary testing, machine refinement, a whole-system stack
bound or energy evidence. Test and audit reports are separate.
`--require rv-refinement` fails with exit 3. Source or target errors use 2,
ELF failures 4, and an unavailable `-Oenergy` profile 5.

## Supported subset

- Plain `.rt`, named fixed scalar parameters, scalar or void results, local
  scalar bindings, conditionals, simple integer matches and acyclic direct
  calls within the module. Public functions use their written C names.
- `bool`, signed and unsigned 8-, 16- and 32-bit integers, 32-bit `usize`
  and `isize`. Use `core::intrinsics::wrapping_add(x, y)` and the analogous
  `wrapping_sub`, `wrapping_mul`, `wrapping_shl` or `wrapping_shr`.
- Unsigned arithmetic contracts with simple AnTT expressions and optional
  definitions in a sibling `specs/Lib.antt`. Definitions must be self-contained
  apart from the mounted standard and native libraries. The code generator
  accepts a larger scalar subset than the contract expression parser.
- No general references, arrays or records, loops, user generics, recursion,
  external calls, Rust dialect, heap, atomics, assembly, floating point or
  64-bit user integers. There is a 255-node limit on the expanded branch
  tree. Frames and incoming arguments together are limited to 2,032 bytes.
  Some diagnostics have only function-level or module-level locations.

[codegen.py](codegen.py) selects RV32 instructions and uses a deterministic
linear scan, keeping live values across calls in saved registers or spill
slots. Outgoing arguments are staged to handle register permutations.
GNU as handles immediate expansion, compression, local branch encoding and
ELF relocations. Both presets simplify boolean returns. `-O3` allows longer
straight-line comparisons to replace branches. Neither preset has been
tuned on silicon. There is no independent long-jump expansion pass.

### Target audit

The self-hosted path goes from `rattle bodies` through
`compiler/backend/build`, ABI layout, codegen and refinement. The existing
`compiler/resolve/src/collect/options.rt` selects x86-64 Linux and
`compiler/lower/src/constants.rt` maps pointer-sized integers to 64 bits.
`backend/abi/layout/src/{evaluate,layout}.rt` use the x86 target. The
baseline generator, foreign ABI, linker and `IsCompiledFrom` theorem share
that machine model. Reusing their objects or verdicts would be unsound.

The reference path now carries an architecture in `Names/Items.antt`.
Literal bounds, constant folding, enum discriminant widths, representation
selection and linked declarations consult it. The default stays x86-64.
RV32 has little-endian 4-byte pointers aligned to 4 bytes, maximum integer
alignment 8, and no OS services. The upstream target schema assumes some
atomics. The port disallows them. Conditional target attributes are rejected.

## Test with EmbSim

The full execution suites need separate access to [EmbSim](https://github.com/mikro-design/embsim).
They require no chip checkout, board SDK, RTL simulator or hardware. Use the
same source tree for the executable and the single-step API. The host tools
above, a cross GCC and RISC-V-capable Clang must be available.

Use EmbSim v0.2.1 or newer for the decoder fixes. The tests also need the
source tree for the simulator API. For a clean build from the release tag use

```sh
rv=rattle/compiler/backend/rv32
out="$PWD/rattle/build/rv32"
export EMBSIM_SRC="$out/embsim"
git clone --branch v0.2.1 --depth 1 https://github.com/mikro-design/embsim.git "$EMBSIM_SRC"
cargo build --locked --release --manifest-path "$EMBSIM_SRC/Cargo.toml" --bin embsim
export EMBSIM="$EMBSIM_SRC/target/release/embsim"
python3 "$rv/tests/isa.py" --out "$out/isa"
CLANG=clang-14 python3 "$rv/tests/run.py" --report "$out/compiler-coverage.json"
```

For an existing install use `EMBSIM` or an `embsim` executable on PATH.
To test the downloaded compiler, add `--compiler /path/to/rattle-rv`
to the `tests/run.py` command.
The ISA suite uses `EMBSIM_SRC` or the checkout above a Cargo-built binary.
It builds the Rust test in a temporary project with Cargo offline. Both
test suites retain reports outside version control.

### What is covered

[imc.rs](tests/imc.rs) provides instruction words and independent expected
effects to the EmbSim single-step API. It checks the next PC, integer
registers, trap cause and the selected memory word. It covers all mnemonics
of [RV32I](https://docs.riscv.org/reference/isa/v20260120/unpriv/rv32.html),
[M](https://docs.riscv.org/reference/isa/v20260120/unpriv/m-st-ext.html)
and the integer portion of
[C](https://docs.riscv.org/reference/isa/v20260120/unpriv/c-st-ext.html).
Counts use canonical instructions and exclude assembler aliases.

| ISA test | Local result on v0.2.1 |
|---|---|
| Instruction names | 40 I, 8 M, 27 C, all 75 exercised |
| Named instruction checks | 4,518,488 passed |
| First halfwords | All 65,536 fetched and classified. Single-stepped all 49,152 16-bit encodings, including hints, reserved and unsupported forms. The other 16,384 begin longer instructions |
| Register and immediate fields | All register triples for register-register ALU and M, all 12-bit immediates for ALU, memory and JALR, both U-type operations over all 20-bit fields |
| Control flow | Every branch and JAL displacement, both outcomes of conditional branches, odd fetch fault and 32-bit instructions crossing a line |
| [Object audit](tests/encoding.py) | 71 allowed mnemonics accepted. FENCE, ECALL, EBREAK and C.EBREAK correctly rejected for portable Rattle objects |
| Assembler layout | 29 checks across endpoints, widening, explicit long calls and a widening cascade |

The portable ELF harness uses strict RV32IMC, 2 MiB of test RAM, an explicit
4 KiB stack, a step limit and a semihosted exit. The architectural test
disables semihosting to check ECALL traps. The compiler suite uses EmbSim
execution edges and linked ELF symbols to count only Rattle code. It fails
if any instruction address in the measured functions goes unexecuted.
The ISA suite also exercises instructions outside the scalar compiler's
current output. Neither suite proves correctness for every operand state.

| Compiler test | Local result at both `-Os` and `-O3` |
|---|---|
| Dynamic coverage | 304 of 304 instruction sites across 42 Rattle functions at each preset, 35 distinct mnemonics |
| Scalar differential tests | 26 Rattle operators, each compared against Python over 324 directed and 10,000 seeded pairs |
| Generated budget leaf | 22 bytes, 7 instructions, 0-byte frame |
| GCC and Clang | Each passed ten directed and 100,000 seeded cases for assembly and both presets |
| ABI | 0, 1, 8, 9 and 12 arguments, nested calls, narrow values, saved registers, stack alignment and canary. Reverse calls use test-only weak symbol substitution |
| M arithmetic | Additional assembly probe checked all eight instructions against Python on 10,049 pairs each |

The host tests used xPack GCC 15.2.0-1, GNU binutils 2.45 and Clang 14.0.0.
The budget suite uses ten fixed cases and xorshift32 seed `0x32c0ffee`.
The compiler independently orders
multiply and subtract. Mutation tests cover strict inequality, a missing
guard, unsafe arithmetic and target changes.
