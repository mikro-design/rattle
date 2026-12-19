"""Run independently executed instruction samples through the portable ELF audit."""
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from elf import ISA, inspect, tool
from mir import Error


def assemble(root, code):
    path = root / "probe.o"
    source = root / "probe.s"
    source.write_text(".attribute stack_align,16\n.section .text.probe,\"ax\",@progbits\n"
                      ".balign 2\n.globl probe\n.type probe,@function\nprobe:\n" +
                      code + "\n.size probe,.-probe\n")
    tool("as", "-mno-relax", "-march=rv32imc", "-mabi=ilp32", "-o", path, source)
    return path


def layout(root):
    # Delta is measured before any widening. The final address can move.
    count = 0
    for prefix, op, width, minimum, wide in (
            ("beqz a0,", "c.beqz", 2, -256, "beq"),
            ("bnez a0,", "c.bnez", 2, -256, "bne"),
            ("j ", "c.j", 2, -2048, "jal"),
            ("jal ", "c.jal", 2, -2048, "jal"),
            ("beqz t0,", "beq", 4, -4096, "bne"),
            ("bnez t0,", "bne", 4, -4096, "beq"),
            ("jal ra,", "jal", 4, -1048576, "auipc")):
        for delta in (minimum-2, minimum, -minimum-2, -minimum):
            far = not minimum <= delta <= -minimum-2
            # GNU as does not synthesize a far JAL. Use the same nonrelaxing
            # call pair as the compiler does for inter-function transfers.
            jump = ("call " if far and op == "jal" else prefix) + "target"
            if delta < 0:
                body = f"target: .space {-delta}\nsite: {jump}"
            else:
                body = f"site: {jump}\n.space {delta-width}\ntarget: nop"
            path = assemble(root, body)
            elf = root / "probe.elf"
            tool("ld", "-melf32lriscv", "--no-relax", "-e", "probe", "-o", elf, path)
            syms = {name: int(addr, 16) for addr, _, name in
                    (line.split() for line in tool("nm", elf).splitlines() if len(line.split()) == 3)}
            pc = syms["site"]
            listing = tool("objdump", "-d", "-Mno-aliases", f"--start-address={pc}",
                           f"--stop-address={pc+8}", elf)
            rows = re.findall(r"(?m)^\s*[a-f0-9]+:\s+[a-f0-9]+\s+(\S+)\s+(.*)$", listing)
            assert rows[0][0] == (wide if far else op), (delta, listing)
            if far and width == 4:
                assert rows[1][0] == ("jalr" if op == "jal" else "jal"), listing
            target = syms["target"]
            assert re.search(rf"\b{target:x} <(target|probe)>", listing), listing
            count += 1
    # The inner jump expands first, pushing a previously in-range branch
    # past +254. Both instructions must be widened in the final object.
    path = assemble(root, "beqz a0,near\nj far\n.space 250\nnear: nop\n.space 2048\nfar: ret")
    dis = tool("objdump", "-d", "-Mno-aliases", path)
    assert re.search(r"\bbeq\s+.*<near>", dis) and re.search(r"\bjal\s+.*<far>", dis), dis
    return count+1


def validate(samples):
    excluded = {"fence", "ecall", "ebreak", "c.ebreak"}
    allowed = set(samples) - excluded
    assert allowed == ISA, allowed ^ ISA

    def encode(name):
        return f".insn {2 if name.startswith('c.') else 4}, {samples[name]:#x}"

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        obj = assemble(root, "\n".join(encode(name) for name in sorted(allowed)))
        actual = set(inspect(obj)[3]["instructions"])
        assert actual == allowed, allowed ^ actual
        for name in sorted(excluded):
            try:
                inspect(assemble(root, encode(name)))
            except Error as exc:
                assert "forbidden instruction" in str(exc) and name in str(exc), exc
            else:
                raise AssertionError(f"accepted {name}")
        checks = layout(root)
    return dict(accepted=sorted(allowed), rejected=sorted(excluded), layout_checks=checks)
