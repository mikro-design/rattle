"""Run the pinned AnTT frontend, then promote nonescaping scalar MIR storage."""
import json
import os
from pathlib import Path
import re
import subprocess
from dataclasses import dataclass

HERE = Path(__file__).resolve().parent
RATTLE = HERE.parents[2]
ANTT = Path(os.environ.get("ANTT", RATTLE.parent / "antt/target/release/antt")).resolve()
TYPES = {"unit": "void", "bool": "_Bool", "usize": "uint32_t", "isize": "int32_t"}
for sign in "iu":
    for bits in (8, 16, 32):
        TYPES[f"{sign}{bits}"] = ("u" if sign == "u" else "") + f"int{bits}_t"


class Error(Exception):
    def __init__(self, message, status=2):
        super().__init__(message)
        self.status = status


def width(ty):
    if ty in ("unit", "bool"):
        return 1
    return 32 if ty.endswith("size") else int(ty[1:])


def bias(ty):
    return 1 << (width(ty) - 1) if ty.startswith("i") else 0


def scalar(ty):
    if isinstance(ty, tuple) and ty[0] == "int":
        ty = ty[1]
    if ty not in TYPES:
        raise Error(f"unsupported RV32 scalar type {ty}")
    return ty


def project(folder, name, mounts):
    (folder / "src").mkdir(parents=True)
    mounts.update({"native": RATTLE / "antt/lib/native", "std": RATTLE / "antt/lib"})
    (folder / "antt-project.json").write_text(json.dumps({
        "name": name, "mounts": {key: str(path) for key, path in mounts.items()},
        "native-extensions": ["nat", "char", "string"],
    }))
    return folder / "src/Lib.antt"


def antt(*args):
    if not ANTT.is_file():
        raise Error(f"missing {ANTT}, run the host bootstrap in the RV32 README", 3)
    return subprocess.run([ANTT, *args], capture_output=True, text=True)


def frontend(source, work):
    """Only byte literals enter the AnTT program. Never splice Rattle text."""
    module = project(work / "frontend", "BuildRV32", {
        "RattleRV32": HERE, "RattleReference": RATTLE / "reference",
        "RattleLanguage": RATTLE / "logic/semantics/language",
    })

    def literal(data):
        return "[ " + ", ".join(map(str, data)) + " ]" if data else "[]"

    module.write_text(f"""from RattleRV32 use Export, compile
from RattleReference.Prelude use Outcome, List, accepted, refused, [], ◌∷◌
use RattleLanguage.Syntax as M

abbrev pub value : Outcome (List Export × Unit)
value = compile {literal((HERE / 'core.rt').read_bytes())} {literal(source)} tt
""")
    run = antt("nf", "--whole", "--step-limit", "4000000000", module, "value")
    if run.returncode:
        raise Error(run.stderr + antt("check", module).stderr, 3)
    if not run.stdout.startswith("accepted "):
        raise Error(run.stdout.strip())
    return run.stdout


class Reader:
    """Read the pinned normal form notation, including its infix list constructor."""
    def __init__(self, data):
        self.tokens = iter(re.findall(r"[\w.]+|\[\]|[^\s]", data) + [""])
        self.token = next(self.tokens)

    def take(self, expected=None):
        token = self.token
        if not token or (expected and token != expected):
            raise Error(f"unexpected MIR token {token!r}, expected {expected}")
        self.token = next(self.tokens)
        return token

    def atom(self):
        t = self.take()
        if t == "record":
            self.take("{")
            fields = {}
            while self.token != "}":
                key = self.take()
                self.take("=")
                fields[key] = self.value()
                if self.token != "}":
                    self.take(";")
            self.take("}")
            return fields
        if t == "(":
            items = [self.value()]
            while self.token == ",":
                self.take()
                items.append(self.value())
            self.take(")")
            return tuple(items) if len(items) > 1 else items[0]
        if t == "[]":
            return []
        if t.isdigit():
            return int(t)
        if t.startswith("M."):
            return t[2:]
        if t in ("std.Bool.true", "std.Bool.false"):
            return t.endswith(".true")
        raise Error(f"unsupported MIR token {t!r}")

    def value(self):
        items = []
        while True:
            args = [self.atom()]
            while self.token and self.token not in ("∷", ";", ",", "}", ")"):
                args.append(self.atom())
            value = tuple(args) if len(args) > 1 else args[0]
            if self.token != "∷":
                if not items:
                    return value
                if value != []:
                    raise Error("unterminated MIR list")
                return items
            items.append(value)
            self.take()

    def read(self):
        self.take("accepted")
        exports, unit = self.value()
        if unit != {} or self.token or not exports:
            raise Error("expected a nonempty module of scalar functions")
        return exports


@dataclass(eq=False)
class Value:
    ty: str
    op: str
    args: tuple = ()
    data: int | str | None = None


@dataclass
class Return:
    value: Value


@dataclass
class Branch:
    condition: Value
    yes: list
    no: list


def decode(data):
    return bytes(data).decode()


def identifier(raw):
    name = decode(raw)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name):
        raise Error(f"expected plain C identifier, got {name!r}")
    return name


class Function:
    def __init__(self, item):
        self.name = identifier(item["name"])
        self.external = item["external"]
        self.id = item["id"]
        self.names = [identifier(n) for n in item["names"]]
        self.contracts = [(decode(k), decode(body)[1:-1].strip()) for k, body in item["contracts"]]
        f = item["mir"]
        self.params = [Value(scalar(t), "arg", data=i) for i, t in enumerate(f["parameters"])]
        if len(set(self.names)) != len(self.params) or any(p.ty == "unit" for p in self.params):
            raise Error("expected distinct, scalar parameters")
        self.result = scalar(f["result"])
        self.locals = f["parameters"] + f["variables"]
        self.calls = set()
        self.paths = 0
        self.code = self.lower(f["body"], (), (), dict(enumerate(self.params)))

    def lower(self, body, pending, exits, values):
        # A continuation is (body, rest, enclosing block targets). Each edge gets
        # its own snapshot. This avoids parallel copies at joins for small DAGs.
        self.paths += 1
        if self.paths > 255:
            raise Error("too many scalar paths")
        code = []

        def get(key):
            if key not in values:
                raise Error(f"uninitialized or escaping MIR local {key}")
            return values[key]

        def operand(arg):
            match arg:
                case ("copy", n):
                    return get(n)
                case ("constant", t, bits):
                    ty = scalar(t)
                    if bias(ty) and bits >= bias(ty):
                        bits -= 2 * bias(ty)
                    return Value(ty, "constant", data=bits)
            raise Error(f"unsupported operand {arg}")

        def emit(n, op, args, data=None):
            val = Value(scalar(self.locals[n]), op, args, data)
            code.append(val)
            values[n] = val

        while True:
            if body == "skip":
                if not pending:
                    raise Error("MIR falls through without a return")
                body, pending, exits = pending
                continue
            if not isinstance(body, tuple) or body[0] != "seq":
                raise Error("expected MIR sequence")
            _, stmt, rest = body
            after = (rest, pending, exits)
            match stmt:
                case ("block", nested):
                    exits = (after,) + exits
                    body, pending = nested, after
                    continue
                case ("with_storage", n, ty, nested):
                    scalar(ty)
                    values.pop(("slot", n), None)
                    body, pending = nested, after
                    continue
                case ("exit", depth):
                    body, pending, exits = exits[depth]
                    continue
                case ("cond", test, yes, no):
                    code.append(Branch(operand(test),
                                       self.lower(yes, after, exits, values.copy()),
                                       self.lower(no, after, exits, values.copy())))
                    return code
                case ("return", arg):
                    return code + [Return(operand(arg))]
                case ("store", ("deref", ("copy", ptr), _), arg):
                    values["slot", ptr] = operand(arg)
                case ("assign", n, ("load", ("deref", ("copy", ptr), _))):
                    values[n] = get(("slot", ptr))
                case ("assign", n, ("operand", arg)):
                    values[n] = operand(arg)
                case ("assign", n, ("binary", op, _, a, b)):
                    op, mode = op if isinstance(op, tuple) else (op, "strict")
                    if mode not in ("strict", "wrapping"):
                        raise Error(f"unsupported arithmetic mode {mode}")
                    emit(n, op, (operand(a), operand(b)), mode)
                case ("assign", n, ("unary", op, _, arg)):
                    emit(n, op, (operand(arg),))
                case ("assign", n, ("cast", _, _, arg)):
                    emit(n, "cast", (operand(arg),))
                case ("call", n, ("function", callee, []), args):
                    self.calls.add(callee)
                    emit(n, "call", tuple(map(operand, args)), callee)
                case _:
                    tag = stmt[0] if isinstance(stmt, tuple) else stmt
                    raise Error(f"unsupported or reachable invalid MIR statement {tag}")
            body = rest


def functions(raw):
    by_id = {}
    for item in Reader(raw).read():
        try:
            f = Function(item)
        except Error as exc:
            raise Error(f"{decode(item['name'])}: {exc}", exc.status) from exc
        by_id[f.id] = f
    if len({f.name for f in by_id.values()}) != len(by_id):
        raise Error("duplicate C symbol")
    seen = set()

    def visit(f, active):
        if f.id in active:
            raise Error(f"{f.name}: recursive call")
        if f.id not in seen:
            for callee in sorted(f.calls):
                if callee not in by_id:
                    raise Error(f"{f.name}: unresolved call")
                visit(by_id[callee], active | {f.id})
            seen.add(f.id)

    for f in by_id.values():
        visit(f, set())
    return by_id
