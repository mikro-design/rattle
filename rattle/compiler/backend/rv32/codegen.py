"""RV32IMC integer selection and ILP32 calls. GNU as encodes and compresses."""
from mir import Branch, Error, Return, TYPES, Value, bias, width

ARG = [f"a{i}" for i in range(8)]
SAVED = [f"s{i}" for i in range(12)]
# t0..t2 are reload/result temporaries. t6 is reserved for long jumps.
VOLATILE = ARG + ["t3", "t4", "t5"]
M_OPS = ("mul", "mulh", "mulhsu", "mulhu", "div", "divu", "rem", "remu")


def header(functions):
    lines = ["#pragma once", "#include <stdint.h>", ""]
    for f in functions.values():
        if f.external:
            args = ", ".join(TYPES[p.ty] for p in f.params) or "void"
            lines.append(f"{TYPES[f.result]} {f.name}({args});")
    return "\n".join(lines) + "\n"


def prune_ranges(code, bounds):
    # Integer matches lower to repeated range checks on the same SSA value.
    # A half-open interval per value is enough to discard impossible arms.
    node = code[-1]
    if not isinstance(node, Branch):
        return code
    test = node.condition
    yes = no = bounds
    if test.op in ("lt", "ge", "le", "gt"):
        value, limit = test.args
        if limit.op == "constant":
            low, high = bounds.get(value, (-bias(value.ty), (1 << width(value.ty)) - bias(value.ty)))
            cut = limit.data + int(test.op in ("le", "gt"))
            below = {**bounds, value: (low, min(high, cut))}
            above = {**bounds, value: (max(low, cut), high)}
            yes, no = (below, above) if test.op in ("lt", "le") else (above, below)
            if yes[value][0] >= yes[value][1]:
                return code[:-1] + prune_ranges(node.no, no)
            if no[value][0] >= no[value][1]:
                return code[:-1] + prune_ranges(node.yes, yes)
    node.yes = prune_ranges(node.yes, yes)
    node.no = prune_ranges(node.no, no)
    return code


def simplify(code, speed):
    # Turn a diamond returning {0,1} into the comparison or its inverse.
    node = code[-1]
    if isinstance(node, Branch):
        node.yes = simplify(node.yes, speed)
        node.no = simplify(node.no, speed)
        if (len(node.yes) == len(node.no) == 1
                and isinstance(node.yes[0], Return) and isinstance(node.no[0], Return)):
            y, n = node.yes[0].value, node.no[0].value
            if y.op == n.op == "constant" and {y.data, n.data} == {0, 1}:
                v = node.condition
                if y.data == 0:
                    v = Value("bool", "not", (v,))
                    return code[:-1] + [v, Return(v)]
                return code[:-1] + [Return(v)]
        # if fail { 0 } else { x <= y } becomes !(fail | (y < x)).
        # Only speculate total, side-effect-free machine instructions. The
        # original MIR paths have already been checked before selection.
        yes, no = node.yes, node.no
        safe = {"add", "sub", "mul", "cast", "bit_or", "bit_and", "bit_xor"}
        if (len(yes) == 1 and isinstance(yes[0], Return)
                and yes[0].value.op == "constant" and yes[0].value.data == 0
                and len(no) >= 2 and isinstance(no[-1], Return)
                and no[-1].value is no[-2] and no[-2].op in ("le", "ge")
                and all(v.op in safe for v in no[:-2])
                and (speed or len(no) <= 6)):
            compare = no[-2]
            args = compare.args[::-1] if compare.op == "le" else compare.args
            too_large = Value("bool", "lt", args)
            failed = Value("bool", "bit_or", (node.condition, too_large))
            allowed = Value("bool", "not", (failed,))
            return code[:-1] + no[:-2] + [too_large, failed, allowed, Return(allowed)]
    return code


def linearize(code):
    for node in code:
        yield node
        if isinstance(node, Branch):
            yield from linearize(node.yes)
            yield from linearize(node.no)


class Frame:
    """DFS order over a tree gives conservative intervals across either arm."""
    def __init__(self, f):
        sequence = list(linearize(f.code))
        last, calls = {}, []
        self.outgoing = 0
        for i, node in enumerate(sequence):
            if isinstance(node, Branch):
                uses = (node.condition,)
            elif isinstance(node, Return):
                uses = (node.value,)
            else:
                uses = node.args
                if node.op == "call":
                    calls.append(i)
                    self.outgoing = max(self.outgoing, 4 * len(uses))
            for v in uses:
                last[v] = i
        self.loc = {}
        active = {}
        size = self.outgoing

        def allocate(v, start, choices):
            nonlocal size
            if v not in last:
                return
            if any(start < call < last[v] for call in calls):
                choices = SAVED
            for reg in choices:
                if active.get(reg, -2) < start:
                    active[reg] = last[v]
                    self.loc[v] = reg
                    return
            self.loc[v] = size
            size += 4

        for i, v in enumerate(f.params):
            allocate(v, -1, [ARG[i]] if i < 8 else VOLATILE + SAVED)
        for i, node in enumerate(sequence):
            if isinstance(node, Value):
                # Inputs are read before the output is written, including call
                # arguments, which have all been staged before a0 is clobbered.
                for a in node.args:
                    if last.get(a) == i and a in self.loc:
                        active[self.loc[a]] = i - 1
                allocate(node, i, VOLATILE + SAVED)
        self.saved = {}
        for reg in (["ra"] if calls else []) + SAVED:
            if reg == "ra" or reg in active:
                self.saved[reg] = size
                size += 4
        self.size = (size + 15) & ~15
        if self.size + 4 * max(0, len(f.params) - 8) > 2032:
            raise Error(f"{f.name}: frame too large for signed 12-bit accesses")


class Emitter:
    def __init__(self, functions, f, speed):
        self.functions = functions
        self.f = f
        f.code = simplify(prune_ranges(f.code, {}), speed)
        self.frame = Frame(f)
        f.frame = self.frame.size
        self.lines = []
        self.label = 0

    def emit(self, op, *args):
        self.lines.append(f"    {op} " + ", ".join(map(str, args)))

    def move(self, dest, src):
        if src == "zero":
            self.emit("li", dest, 0)
        elif dest != src:
            self.emit("mv", dest, src)

    def read(self, v, temp):
        if v.op == "constant":
            if v.data == 0:
                return "zero"
            self.emit("li", temp, v.data)
            return temp
        loc = self.frame.loc[v]
        if isinstance(loc, int):
            self.emit("lw", temp, f"{loc}(sp)")
            return temp
        return loc

    def write(self, v, reg):
        loc = self.frame.loc.get(v)
        if isinstance(loc, int):
            self.emit("sw", reg, f"{loc}(sp)")
        elif loc:
            self.move(loc, reg)

    def call(self, v):
        # Stack args start at 0(sp). Stage a0-a7 above them, so permutations
        # and repeated arguments never overwrite a pending source.
        extra = max(0, len(v.args) - 8)
        for i, a in enumerate(v.args):
            slot = i - 8 if i >= 8 else extra + i
            self.emit("sw", self.read(a, "t0"), f"{slot*4}(sp)")
        for i, r in enumerate(ARG[:len(v.args)]):
            self.emit("lw", r, f"{(extra+i)*4}(sp)")
        self.emit("call", self.functions[v.data].name)
        self.write(v, "a0")

    def arithmetic(self, v):
        if v.op == "call":
            self.call(v)
            return
        if v not in self.frame.loc:
            return
        d = self.frame.loc[v]
        if isinstance(d, int):
            d = "t2"
        op = v.op
        a = self.read(v.args[0], "t0")
        b = self.read(v.args[1], "t1") if len(v.args) == 2 else None
        signed = bool(bias(v.args[0].ty))
        bits = width(v.ty)
        if op == "cast":
            # A checked cast preserves the mathematical value. All narrow
            # values are already extended to XLEN, even across the C boundary.
            self.move(d, a)
        elif op == "not":
            if v.ty == "bool":
                self.emit("xori", d, a, 1)
            else:
                self.emit("not", d, a)
        elif op == "neg":
            self.emit("neg", d, a)
        elif op in ("eq", "ne"):
            self.emit("xor", d, a, b)
            self.emit("seqz" if op == "eq" else "snez", d, d)
        elif op in ("lt", "le", "gt", "ge"):
            if op in ("gt", "le"):
                a, b = b, a
            self.emit("slt" if signed else "sltu", d, a, b)
            if op in ("le", "ge"):
                self.emit("xori", d, d, 1)
        else:
            if op in ("div", "rem") and not signed:
                op += "u"
            if op in ("shl", "shr"):
                if v.data == "wrapping" and bits < 32:
                    self.emit("andi", "t1", b, bits - 1)
                    b = "t1"
                op = "sll" if op == "shl" else ("sra" if signed else "srl")
            op = op.removeprefix("bit_")
            if op not in (*M_OPS, "add", "sub", "and", "or", "xor", "sll", "sra", "srl"):
                raise Error(f"no instruction for {op}")
            self.emit(op, d, a, b)
        if bits in (8, 16) and (op in ("sll", "not") or v.data == "wrapping"):
            self.emit("slli", d, d, 32 - bits)
            self.emit("srai" if bias(v.ty) else "srli", d, d, 32 - bits)
        self.write(v, d)

    def body(self, code):
        for v in code:
            if isinstance(v, Return):
                if self.f.result != "unit":
                    self.move("a0", self.read(v.value, "a0"))
                for reg, offset in self.frame.saved.items():
                    self.emit("lw", reg, f"{offset}(sp)")
                if self.frame.size:
                    self.emit("addi", "sp", "sp", self.frame.size)
                self.emit("jr", "ra")
            elif isinstance(v, Branch):
                self.label += 1
                label = f".L{self.f.id}_{self.label}"
                self.emit("beqz", self.read(v.condition, "t0"), label)
                self.body(v.yes)
                self.lines.append(label + ":")
                self.body(v.no)
            else:
                self.arithmetic(v)

    def assembly(self):
        name = self.f.name
        self.lines += [f'.section .text.{name},"ax",@progbits', ".balign 2"]
        if self.f.external:
            self.lines.append(f".globl {name}")
        self.lines += [f".type {name},@function", name + ":"]
        if self.frame.size:
            self.emit("addi", "sp", "sp", -self.frame.size)
        for reg, offset in self.frame.saved.items():
            self.emit("sw", reg, f"{offset}(sp)")
        for i, v in enumerate(self.f.params):
            if v not in self.frame.loc:
                continue
            if i < 8:
                self.write(v, ARG[i])
            else:
                # Clang can leave the high bits unspecified in stack slots.
                load = {"i8": "lb", "u8": "lbu", "i16": "lh", "u16": "lhu",
                        "bool": "lbu"}.get(v.ty, "lw")
                self.emit(load, "t0", f"{self.frame.size+(i-8)*4}(sp)")
                self.write(v, "t0")
        self.body(self.f.code)
        self.lines.append(f".size {name}, .-{name}\n")
        return "\n".join(self.lines)


def assembly(functions, speed=False):
    return (".attribute stack_align, 16\n.option norelax\n.option rvc\n" +
            "\n".join(Emitter(functions, f, speed).assembly() for f in functions.values()))
