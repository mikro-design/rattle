"""Verification conditions for the acyclic scalar fragment of RV32 MIR.

The VC generator, like the translation to MIR, is trusted. AnTT must check
every path, including safety of operations whose result the caller discards.
"""
import re

from mir import Branch, Error, Return, antt, bias, project, width

PRELUDE = """from Prim.Native.Nat use ℕ, ◌+◌, ◌-◌, ◌*◌, ◌/◌, ◌%◌, ◌<◌, ◌≤◌
from native.Bool use eqb, leb, ltb
from std.Bool use Bool, cond, false, not, true
from std.Path use ◌≡◌
from std.Logic use ◌≢◌
abbrev number : ℕ → ℕ
number x = x

abbrev indicator : Bool → ℕ
indicator b = cond b 1 0
"""


def clause(f, text, args, result=None):
    # Insert only expressions from this small vocabulary, with no possibility
    # of introducing declarations, tactics, binders or holes in the checker.
    subst = dict(zip(f.names, args))
    if result is not None:
        subst["result"] = result
    if (any(bias(v.ty) or v.ty == "bool" for v in f.params)
            or f.result in ("bool", "unit") or bias(f.result)):
        raise Error(f"{f.name}: contracts currently require unsigned integers", 3)
    if "result" in f.names:
        raise Error(f"{f.name}: result is reserved in a contract", 3)
    tokens = re.findall(r"specs\.[A-Za-z_]\w*|\w+|\S", text)
    out = []
    for t in tokens:
        if t in subst:
            out.append(f"({subst[t]})")
        elif (t.isdecimal() or t in ("+", "-", "*", "/", "%", "<", "≤", "≡", "≢",
                                    "(", ")", "ltb", "leb", "eqb", "cond", "true", "false")
              or t.startswith("specs.")):
            out.append(t)
        else:
            raise Error(f"{f.name}: unsupported contract term {t}", 3)
    return " ".join(out)


class Checks:
    def __init__(self, functions, function):
        self.functions = functions
        self.f = function
        self.lines = []
        self.count = 0
        self.fresh = 0
        self.inputs = {}

    def goal(self, facts, predicate, reason):
        self.count += 1
        name = f"f{self.f.id}-{reason}-{self.count}"
        binders = " ".join(f"(v{i} : ℕ)" for i in range(self.fresh))
        assumptions = "".join(f"({fact}) → " for fact in facts)
        args = " ".join([f"v{i}" for i in range(self.fresh)] +
                        [f"h{i}" for i in range(len(facts))])
        self.lines.append(f"{name} : {binders} {'→' if binders else ''} {assumptions}{predicate}")
        self.lines.append(f"{name} {args} = grind\n")

    def unknown(self, ty, facts):
        # Overapproximate values we cannot express in the arithmetic fragment.
        # Every later obligation must hold for *all* such values.
        var = f"v{self.fresh}"
        self.fresh += 1
        facts.append(f"{var} < {1 << width(ty)}")
        return var

    def run(self):
        facts = []
        self.inputs = {v: self.unknown(v.ty, facts) for v in self.f.params}
        for kind, text in self.f.contracts:
            if kind == "requires":
                facts.append(clause(self.f, text, self.inputs.values()))
            elif kind != "ensures":
                raise Error(f"{self.f.name}: unsupported clause {kind}", 3)
        if any(kind == "requires" for kind, _ in self.f.contracts):
            # Force even an unused precondition through the kernel.
            self.goal(facts, "0 ≤ 0", "premises")
        self.walk(self.f.code, facts, self.inputs.copy())
        return "\n".join(self.lines)

    def walk(self, code, facts, values):
        def read(v):
            if v.op == "constant":
                return f"(number {v.data + bias(v.ty)})"
            return values[v]

        for v in code:
            if isinstance(v, Branch):
                for branch, bit in ((v.yes, 1), (v.no, 0)):
                    self.walk(branch, facts + [f"{read(v.condition)} ≡ {bit}"], values.copy())
                return
            if isinstance(v, Return):
                for kind, text in self.f.contracts:
                    if kind == "ensures":
                        self.goal(facts, clause(self.f, text, self.inputs.values(), read(v.value)),
                                  "ensures")
                return
            args = [read(a) for a in v.args]
            if v.op == "call":
                callee = self.functions[v.data]
                for kind, text in callee.contracts:
                    if kind == "requires":
                        self.goal(facts, clause(callee, text, args), "requires")
                values[v] = self.unknown(v.ty, facts)
                for kind, text in callee.contracts:
                    if kind == "ensures":
                        facts.append(clause(callee, text, args, values[v]))
            else:
                values[v] = self.operation(v, args, facts)

    def operation(self, v, args, facts):
        # A signed number x is represented by x + 2^(width-1). Thus comparison
        # preserves order and bounds are always natural-number inequalities.
        op = v.op
        x = args[0]
        y = args[1] if len(args) > 1 else None
        b = bias(v.args[0].ty)
        n = 1 << width(v.ty)
        if op in ("lt", "le", "gt", "ge", "eq", "ne"):
            if op in ("gt", "ge"):
                x, y = y, x
            test = {"eq": "eqb", "ne": "eqb", "lt": "ltb", "gt": "ltb",
                    "le": "leb", "ge": "leb"}[op]
            test = f"({test} {x} {y})"
            if op == "ne":
                test = f"(not {test})"
            return f"(indicator {test})"
        if op == "not":
            return f"({n-1} - {x})"
        if op in ("bit_and", "bit_or", "bit_xor") or v.data == "wrapping":
            return self.unknown(v.ty, facts)
        if op in ("div", "rem"):
            self.goal(facts, f"{y} ≢ {b}", "nonzero")
            if b:
                self.goal(facts + [f"{x} ≡ 0"], f"{y} ≢ {b-1}", "division-overflow")
                return self.unknown(v.ty, facts)
            return f"({x} {'/' if op == 'div' else '%'} {y})"
        if op in ("shl", "shr"):
            k = bias(v.args[1].ty)
            if k:
                self.goal(facts, f"{k} ≤ {y}", "negative-shift")
            self.goal(facts, f"{y} < {k + width(v.ty)}", "shift-width")
            return self.unknown(v.ty, facts)

        # The result rank is positive - negative. Check before using truncated
        # natural-number subtraction, including casts and unary negation.
        if op == "cast":
            if b == bias(v.ty) and width(v.ty) >= width(v.args[0].ty):
                return x
            positive, negative = f"({x} + {bias(v.ty)})", str(b)
        elif op == "neg":
            positive, negative = str(2*b), x
        elif op == "add":
            positive, negative = f"({x} + {y})", str(b)
        elif op == "sub":
            positive, negative = (f"({x} + {b})" if b else x), y
        elif op == "mul":
            positive, negative = f"({x} * {y})", "0"
            if b:
                positive = f"({positive} + {b*b+b})"
                negative = f"({b} * ({x} + {y}))"
        else:
            raise Error(f"unsupported MIR operator {op}")
        if negative != "0":
            self.goal(facts, f"{negative} ≤ {positive}", "underflow")
        self.goal(facts, f"{positive} < ({n} + {negative})", "overflow")
        return positive if negative == "0" else f"({positive} - {negative})"


def prove(functions, specs, work):
    module = project(work / "proof", "ScalarObligations", {})
    prelude = PRELUDE
    if specs is not None:
        (module.parent / "Specs.antt").write_bytes(specs)
        prelude = "mod Specs\nuse ScalarObligations.Specs as specs\n" + prelude
    sections = [prelude]
    for f in functions.values():
        checks = Checks(functions, f)
        sections.append(checks.run())
        f.goals = checks.count
    proof = "\n".join(sections)
    module.write_text(proof)
    run = antt("check", "--no-cache", module.parent)
    if run.returncode:
        raise Error((run.stdout + run.stderr).strip()[:3000], 3)
    return proof
