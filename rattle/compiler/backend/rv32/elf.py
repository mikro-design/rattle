"""Object and final image checks for the non-relaxing RV32 link."""
import hashlib
import io
import json
from pathlib import Path
import os
import re
import shutil
import struct
import subprocess

from elftools.elf.elffile import ELFFile
from elftools.common.exceptions import ELFError

from mir import Error
from codegen import M_OPS

PREFIXES = ["riscv-none-elf-", "riscv32-unknown-elf-", "riscv64-unknown-elf-"]
PREFIX = os.getenv("CROSS_COMPILE") or next((p for p in PREFIXES if shutil.which(p + "as")), "")
ISA = set("""lui auipc jal jalr beq bne blt bge bltu bgeu lb lh lw lbu lhu sb sh sw
    addi slti sltiu xori ori andi slli srli srai add sub sll slt sltu xor srl sra or and
    c.addi4spn c.lw c.sw c.addi c.jal c.li c.addi16sp c.lui c.srli c.srai c.andi
    c.sub c.xor c.or c.and c.j c.beqz c.bnez c.slli c.lwsp c.jr c.mv c.jalr c.add c.swsp
    c.nop""".split()) | set(M_OPS)
# Linked firmware may use these extensions in its startup and C runtime.
BOARD = set("""csrrw csrrs csrrc csrrwi csrrsi csrrci fence fence.i ecall ebreak c.ebreak
    mret wfi sh1add sh2add sh3add andn orn xnor clz ctz cpop max maxu min minu sext.b
    sext.h zext.h rol ror rori orc.b rev8 bclr bclri bext bexti binv binvi bset bseti""".split())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check(ok, message):
    if not ok:
        raise Error(message, 4)


def tool(name, *args):
    check(PREFIX, "set CROSS_COMPILE to the RISC-V GNU tool prefix")
    try:
        result = subprocess.run([PREFIX + name, *args], capture_output=True, text=True,
                                env={**os.environ, "LC_ALL": "C"})
    except OSError as e:
        raise Error(str(e), 4) from e
    check(not result.returncode, result.stderr or f"{name} failed")
    return result.stdout


def attributes(path, board):
    attrs = tool("readelf", "-A", path)
    check("Tag_RISCV_stack_align: 16-bytes" in attrs, "missing 16-byte stack alignment")
    match = re.search(r'Tag_RISCV_arch: "([^"]+)"', attrs)
    check(match, "missing RISC-V attributes")
    required = {"rv32i2p1", "m2p0", "c2p0"}
    allowed = required | {"zmmul1p0", "zca1p0"}
    if board:
        allowed |= {"b1p0", "zicsr2p0", "zifencei2p0", "zba1p0", "zbb1p0", "zbs1p0"}
    check(required <= set(match[1].split("_")) <= allowed, "incompatible ISA " + match[1])
    return match[1]


def decode(path, section, ranges, board):
    # Match disassembler bytes to the ELF contents. A skipped mapping symbol,
    # a truncated last instruction or a run of suppressed zeroes must fail.
    data = section.data()
    base = section["sh_addr"]
    offset = 0
    boundaries = set()
    used = set()
    for line in tool("objdump", "-dz", "-Mno-aliases", "-j", section.name, path).splitlines():
        row = re.match(r"\s*([0-9a-f]+):\s+([0-9a-f]+)\s+(\S+)", line)
        if not row:
            continue
        addr, raw, op = int(row[1], 16), bytes.fromhex(row[2])[::-1], row[3]
        # Binutils 2.45 prints the canonical C.NOP as c.addi zero,0.
        if raw == b"\x01\x00" and op == "c.addi":
            op = "c.nop"
        owner = next(((name, start) for name, start, end in ranges if start <= addr < end),
                     (section.name, base))
        where = f"{owner[0]}+0x{addr-owner[1]:x} {raw.hex()} {op}"
        check(addr == base + offset and not addr % 2 and len(raw) in (2, 4)
              and raw == data[offset:offset+len(raw)], "invalid encoding at " + where)
        pad = board and owner[0] == section.name and raw == b"\0\0"
        check(pad or op in ISA or board and op in BOARD, "forbidden instruction at " + where)
        if not pad:
            used.add(op)
        boundaries.add(addr)
        offset += len(raw)
    check(offset == len(data), f"undecoded bytes at {section.name}+0x{offset:x}")
    boundaries.add(base + offset)
    for name, start, end in ranges:
        check(start in boundaries and end in boundaries, f"misaligned function {name}")
    return used


def inspect(path, board=False):
    try:
        raw = path.read_bytes()
        elf = ELFFile(io.BytesIO(raw))
        check(elf.elfclass == 32 and elf.little_endian and elf["e_machine"] == "EM_RISCV"
              and elf["e_type"] == ("ET_EXEC" if board else "ET_REL")
              and elf["e_flags"] == 1, "expected RV32IMC ILP32 ELF, RVC flag only")
        arch = attributes(path, board)
        table = elf.get_section_by_name(".symtab")
        check(table is not None, "ELF symbol table required")
        functions, calls, used = {}, {}, set()
        for sym in table.iter_symbols():
            idx = sym["st_shndx"]
            check(not sym.name or idx != "SHN_UNDEF", f"unresolved symbol {sym.name}")
            if sym["st_info"]["type"] != "STT_FUNC":
                continue
            sec = elf.get_section(idx)
            start, size = sym["st_value"], sym["st_size"]
            off = start - sec["sh_addr"]
            check(size > 0 and 0 <= off <= sec.data_size-size and sec["sh_flags"] & 4,
                  f"invalid symbol range {sym.name}")
            if not board:
                check(sec.name == ".text." + sym.name and size == sec.data_size
                      and sec["sh_addralign"] >= 2, f"invalid section for {sym.name}")
            check(sym.name not in functions, f"duplicate symbol {sym.name}")
            functions[sym.name] = (start, sec.data()[off:off+size], idx)
        for i, sec in enumerate(elf.iter_sections()):
            check(not sec["sh_flags"] & 0x400 and sec["sh_type"] not in
                  ("SHT_DYNAMIC", "SHT_DYNSYM", "SHT_REL"), f"unsupported section {sec.name}")
            if sec["sh_type"] == "SHT_RELA":
                check(not board, "unexpected remaining relocations")
                caller = elf.get_section(sec["sh_info"]).name.removeprefix(".text.")
                for rel in sec.iter_relocations():
                    target = elf.get_section(sec["sh_link"]).get_symbol(rel["r_info_sym"]).name
                    check(rel["r_info_type"] == 19 and rel["r_addend"] == 0
                          and target in functions and caller in functions, "invalid call relocation")
                    calls.setdefault(caller, []).append((rel["r_offset"], target))
            if sec["sh_flags"] & 4 and sec.data_size:
                check(sec["sh_flags"] & 3 == 2, f"invalid permissions for {sec.name}")
                ranges = [(name, addr, addr+len(data)) for name, (addr, data, idx)
                          in functions.items() if idx == i]
                check(board or ranges, f"unowned code in {sec.name}")
                used |= decode(path, sec, ranges, board)
        check(functions, "no executable functions")
        return elf, functions, calls, {"sha256": digest(raw), "arch": arch, "instructions": sorted(used)}
    except (ELFError, ValueError, IndexError, TypeError, struct.error) as e:
        raise Error(f"invalid ELF {path}: {e}", 4) from e


def board_profile(name):
    """Load an optional zero-based flash and SRAM layout from a local file."""
    if name == "generic":
        return None
    path = os.environ.get("RATTLE_BOARD_PROFILE")
    if not path:
        raise Error("unknown board, set RATTLE_BOARD_PROFILE for a named target")
    profile = json.loads(Path(path).read_text())
    fields = {"address_bits", "flash_size", "sram_start", "sram_size"}
    if (not isinstance(profile, dict) or set(profile) != fields | {"name"}
            or profile["name"] != name or not name
            or any(type(profile[k]) is not int for k in fields)):
        raise Error("invalid or mismatched board profile")
    if not (1 <= profile["address_bits"] <= 32 and profile["sram_size"] > 0
            and 0 < profile["flash_size"] <= profile["sram_start"]
            and profile["sram_start"] + profile["sram_size"] <= 1 << profile["address_bits"]):
        raise Error("invalid flash or SRAM range")
    return profile


def image_ranges(elf, profile):
    bits = profile["address_bits"]
    flash = profile["flash_size"]
    ram = profile["sram_start"]
    ram_end = ram + profile["sram_size"]
    spans, loads = [], []
    for seg in elf.iter_segments():
        if seg["p_type"] != "PT_LOAD":
            continue
        start, length = seg["p_vaddr"], seg["p_memsz"]
        load, size = seg["p_paddr"], seg["p_filesz"]
        end = start + length
        check(size <= length and end <= 1 << bits and load + size <= 1 << bits,
              f"segment outside {bits}-bit address window")
        check((start < flash and end <= flash and not seg["p_flags"] & 2)
              or ram <= start <= end <= ram_end, "outside target flash/SRAM")
        check(not any(a < end and start < b for a, b in spans), "overlapping segments")
        spans.append((start, end))
        if size:
            check(load + size <= flash and len(seg.data()) == size, "invalid flash payload")
            check(not any(a < load+size and load < b for a, b in loads), "overlapping loads")
            loads.append((load, load+size))
    check(loads, "no loadable payload")
    for sec in elf.iter_sections():
        if sec["sh_flags"] & 2 and sec.data_size:
            check(any(seg["p_type"] == "PT_LOAD" and seg.section_in_segment(sec)
                      for seg in elf.iter_segments()), f"unmapped section {sec.name}")
    return {"memory": spans, "payload": loads}


def audit(path, manifest, mapfile, binary=None, hexfile=None, vmem=None, board_name=None):
    data = json.loads(manifest.read_text())
    profile = board_profile(board_name or data["board"])
    check(profile and data.get("board_profile") == profile, "board profile mismatch")
    check(data["schema"] == 1 and data["target"] == "rv32imc" and data["abi"] == "ilp32"
          and data["board"] == profile["name"] and data["pointer_bits"] == 32
          and data["stack_align"] == 16 and data["endianness"] == "little", "manifest target mismatch")
    for name, sha in data["artifacts"].items():
        check("/" not in name and digest((manifest.parent / name).read_bytes()) == sha,
              f"artifact changed since compilation: {name}")
    check(data["object"] in data["artifacts"], "missing build object")
    obj = manifest.parent / data["object"]
    _, original, calls, description = inspect(obj)
    check(description == data["elf"], "object changed since compilation")
    elf, linked, _, report = inspect(path, True)
    report.update(image_ranges(elf, profile))
    report["payload_digests"] = payloads(elf, binary, hexfile, vmem)
    check(original.keys() == data["functions"].keys(), "function list changed")
    symbols = {}
    linkmap = mapfile.read_text()
    for name, (start, raw, _) in original.items():
        check(data["functions"][name]["sha256"] == digest(raw)
              and data["functions"][name]["size"] == len(raw), f"stale coverage for {name}")
        check(name in linked, f"{name} missing after link")
        addr, code, _ = linked[name]
        check(start == 0 and len(raw) == len(code), f"{name} size changed")
        expected = bytearray(raw)
        for off, target in calls.get(name, []):
            check(target in linked, f"missing target {target}")
            delta = linked[target][0] - (addr + off)
            hi = (delta + 2048) >> 12
            struct.pack_into("<II", expected, off, (hi << 12) & 0xfffff000 | 0x97,
                             (delta & 0xfff) << 20 | 0x80e7)
        check(code == expected, f"{name} linked bytes differ")
        if data["functions"][name]["exported"]:
            check(re.search(rf"(?m)^\s*0x0*{addr:x}\s+{name}\s*$", linkmap),
                  f"map disagrees for {name}")
        symbols[name] = {"address": addr, "size": len(code), "sha256": digest(code)}
    report.update(functions=symbols, map_sha256=digest(mapfile.read_bytes()),
                  manifest_sha256=digest(manifest.read_bytes()))
    return report


def read_hex(path):
    """Read Intel HEX data by load address, checking each record checksum."""
    result, base, done = {}, 0, False
    for line in path.read_text().splitlines():
        check(line.startswith(":") and not done, "bad HEX framing")
        record = bytes.fromhex(line[1:])
        check(len(record) >= 5 and len(record) == 5 + record[0] and sum(record) % 256 == 0,
              "bad HEX length or checksum")
        offset, kind = struct.unpack(">HB", record[1:4])
        body = record[4:-1]
        if kind == 0:
            for i, value in enumerate(body, base + offset):
                check(i not in result, f"duplicate HEX address {i:#x}")
                result[i] = value
        elif kind == 1:
            check(not body and offset == 0, "bad HEX end record")
            done = True
        elif kind in (2, 4):
            check(len(body) == 2 and offset == 0, "bad HEX base address")
            base = int.from_bytes(body, "big") << (4 if kind == 2 else 16)
        else:
            check(kind in (3, 5) and len(body) == 4, "unexpected HEX record")
    check(done, "no end record in HEX")
    return result


def payloads(elf, binary, hexfile, vmem):
    image = {}
    for seg in elf.iter_segments():
        if seg["p_type"] == "PT_LOAD":
            image.update(enumerate(seg.data(), seg["p_paddr"]))
    flat = bytes(image.get(i, 0) for i in range(min(image), max(image) + 1))
    artifacts = {}
    if binary:
        check(binary.read_bytes() == flat, "BIN differs from loadable payload")
        artifacts["bin"] = digest(flat)
    if hexfile:
        check(read_hex(hexfile) == image, "HEX differs from loadable payload")
        artifacts["hex"] = digest(hexfile.read_bytes())
    if vmem:
        words = vmem.read_text().split()
        check(all(re.fullmatch("[0-9a-fA-F]{8}", w) for w in words), "bad VMEM32 word")
        data = b"".join(bytes.fromhex(w)[::-1] for w in words)
        check(data == flat, "VMEM32 differs from loadable payload")
        artifacts["vmem32"] = digest(vmem.read_bytes())
    return artifacts
