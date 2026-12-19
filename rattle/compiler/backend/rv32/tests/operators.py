"""Independent scalar oracle and dynamic coverage of compiler-owned code."""
import itertools
import json
import random
import re
import struct

from elf import digest, inspect, tool


def signed(value, bits):
    top = 1 << (bits - 1)
    return (value & (top - 1)) - (value & top)


def results(a, b):
    x, y = signed(a, 32), signed(b, 32)
    q = abs(x) // abs(y) * (-1 if x*y < 0 else 1) if y else 0
    return dict(add32=a+b, sub32=a-b, mul32=a*b, shl32=a << (b & 31),
                shr32=a >> (b & 31), sar32=x >> (b & 31),
                div32=a//b if b else 0, rem32=a%b if b else a,
                sdiv32=q if y != -1 else 0, srem32=x-q*y,
                band=a&b, bor=a|b, bxor=a^b, invert=~a, eq=a==b, ne=a!=b,
                lt=x<y, ge=x>=y, le=a<=b, gt=a>b, add8=signed(a+b, 8),
                sub16=(a-b)&65535, mul16=signed(a*b, 16),
                shl8=(a << (b&7))&255, sar16=signed(a, 16) >> (b&15),
                shr8=(a&255) >> (b&7))


def generate(work):
    rng = random.Random(0x32c0ffee)
    edges = (0, 1, 2, 7, 8, 15, 16, 31, 32, 0x7f, 0x80, 0xff,
             0x7fff, 0x8000, 0xffff, 0x7fffffff, 0x80000000, 0xffffffff)
    pairs = list(itertools.product(edges, repeat=2))
    pairs += [(rng.getrandbits(32), rng.getrandbits(32)) for _ in range(10000)]
    names = list(results(0, 0))
    row = struct.Struct("<" + "I" * (len(names)+2))
    with (work / "vectors.bin").open("wb") as stream:
        for a, b in pairs:
            stream.write(row.pack(a, b, *(v & 0xffffffff for v in results(a, b).values())))
    # Sign/zero extend the narrow arguments exactly as required by ILP32.
    asm = ['.section .rodata', '.balign 4', 'vectors: .incbin "vectors.bin"', 'end:',
           '.text', '.global test', 'test:', 'addi sp,sp,-16', 'sw ra,0(sp)',
           'sw s0,4(sp)', 'sw s1,8(sp)', 'la s0,vectors', 'la s1,end', '1:']
    for i, name in enumerate(names):
        a, b = {"add8": ("lb","lb"), "sub16": ("lhu","lhu"), "mul16": ("lh","lh"),
                "shl8": ("lbu","lw"), "sar16": ("lh","lw"),
                "shr8": ("lbu","lw")}.get(name, ("lw","lw"))
        asm += [f"{a} a0,0(s0)", f"{b} a1,4(s0)", f"call {name}",
                f"lw t0,{8+4*i}(s0)", f"li t1,{i+1}", "bne a0,t0,2f"]
    asm += [f"addi s0,s0,{row.size}", "bne s0,s1,1b", "li t1,0", "2: mv a0,t1",
            "lw ra,0(sp)", "lw s0,4(sp)", "lw s1,8(sp)", "addi sp,sp,16", "ret"]
    (work / "vectors.s").write_text("\n".join(asm)+"\n")
    return len(pairs), names


def coverage(elf, objects):
    """Map EmbSim's retired edges to the linked addresses of Rattle functions."""
    cov = json.loads(elf.with_suffix(".cov").read_text())
    hits = {int(edge.split("->")[0], 16) for edge in cov["edges"]}
    names = {name for obj in objects for name in inspect(obj)[1]}
    symbols = {}
    for line in tool("nm", "-S", elf).splitlines():
        cells = line.split()
        if len(cells) == 4 and cells[3] in names and cells[2] in ("T", "t"):
            start, size = int(cells[0], 16), int(cells[1], 16)
            symbols[cells[3]] = (start, start+size)
    assert set(symbols) == names, names - symbols.keys()
    code = {}
    for line in tool("objdump", "-dz", "-Mno-aliases", elf).splitlines():
        row = re.match(r"\s*([0-9a-f]+):\s+[0-9a-f]+\s+(\S+)", line)
        if row and any(lo <= int(row[1], 16) < hi for lo, hi in symbols.values()):
            code[int(row[1], 16)] = row[2]
    missed = sorted(hex(pc) for pc in code if pc not in hits)
    absent = sorted(name for name, (start, _) in symbols.items() if start not in hits)
    used = sorted({op for pc, op in code.items() if pc in hits})
    assert code and not absent, absent
    print(f"{elf.name} executed {len(code)-len(missed)}/{len(code)} Rattle instructions "
          f"in {len(names)} functions, {len(used)} mnemonics", flush=True)
    return dict(sha256=digest(elf.read_bytes()), functions=sorted(names), instructions=used,
                sites=len(code), missing_addresses=missed)
