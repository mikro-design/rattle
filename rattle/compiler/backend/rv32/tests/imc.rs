// Independent RV32IMC result model. The engine under test only supplies one-step
// execution. No EmbSim instruction constants, decoder, disassembler or ALU helpers.
use embsim_core::SimError;
use embsim_rv32::{Rv32Config, Rv32Sim};
use std::collections::BTreeMap;

const PC: u32 = 0x8000_101e; // also crosses a 32-byte line for a full instruction
const DATA: u32 = 0x8000_4000;
const WORD: u32 = 0x89ab_cdef;
const I: &str = "lui auipc jal jalr beq bne blt bge bltu bgeu lb lh lw lbu lhu sb sh sw
    addi slti sltiu xori ori andi slli srli srai add sub sll slt sltu xor srl sra or and
    fence ecall ebreak";
const M: &str = "mul mulh mulhsu mulhu div divu rem remu";
const C: &str = "c.addi4spn c.lw c.sw c.nop c.addi c.jal c.li c.addi16sp c.lui c.srli
    c.srai c.andi c.sub c.xor c.or c.and c.j c.beqz c.bnez c.slli c.lwsp c.jr c.mv
    c.ebreak c.jalr c.add c.swsp";

type Counts = BTreeMap<&'static str, usize>;
type Regs = [u32; 32];

struct Suite {
    cpu: Rv32Sim,
    instructions: Counts,
    samples: BTreeMap<&'static str, u32>,
    classes: Counts,
    failures: Counts,
}

#[derive(Debug)]
enum Effect {
    Reg(usize, u32),
    Jump(usize, u32),
    Load(usize, u32, u32),
    Store(u32, u32),
    Trap(u32),
    None,
}

use Effect::*;

impl Suite {
    fn new() -> Self {
        let mut cpu = Rv32Sim::new(Rv32Config {
            strict: true,
            semihosting: false,
            coverage: false,
            track_accesses: false,
            ..Rv32Config::default()
        });
        cpu.configure_isa("rv32imc").unwrap();
        cpu.add_memory_region(0x8000_0000, 0x8001_0000, "test")
            .unwrap();
        Self {
            cpu,
            instructions: Counts::new(),
            samples: BTreeMap::new(),
            classes: Counts::new(),
            failures: Counts::new(),
        }
    }

    fn check(&mut self, name: &'static str, op: u32, regs: Regs, effect: Effect) {
        let pc = self.pc(name);
        let cpu = &mut self.cpu;
        let width = if op & 3 == 3 { 4 } else { 2 };
        let mut next = pc + width;
        let mut expected = regs;
        let mut cause = Option::None;
        let mut memory = DATA;
        let mut value = WORD;
        match effect {
            Reg(d, v) => expected[d] = v,
            Jump(link, target) => {
                expected[link] = next;
                next = target;
            }
            Load(d, addr, v) => {
                expected[d] = v;
                memory = addr;
            }
            Store(addr, v) => {
                memory = addr;
                value = v;
            }
            Trap(n) => {
                cause = Some(n);
                next = pc;
            }
            Effect::None => {}
        }
        expected[0] = 0;
        // Use a different value at every other word address. Undo stores after each step.
        cpu.pc = pc;
        cpu.regs = regs;
        cpu.store_word(memory, WORD).unwrap();
        cpu.write_memory(pc, &op.to_le_bytes()).unwrap();
        let actual = match cpu.step_no_trap_handling() {
            Ok(()) => Option::None,
            Err(SimError::Trap(t)) => Some(t.cause),
            Err(e) => panic!("{name} {op:08x} {e:?}"),
        };
        let observed = cpu.load_word(memory).unwrap();
        cpu.store_word(memory, 0).unwrap();
        if actual != cause || cpu.pc != next || cpu.regs != expected || observed != value {
            let count = self.failures.entry(name).or_default();
            if *count < 2 {
                let diffs: Vec<_> = (0..32)
                    .filter(|&i| cpu.regs[i] != expected[i])
                    .map(|i| (i, expected[i], cpu.regs[i]))
                    .collect();
                eprintln!("{name} op={op:#010x} pc={pc:#x} want {effect:?}, trap {cause:?}/{actual:?}, next {next:#x}/{:#x}, memory {value:#x}/{observed:#x}, registers {diffs:?}", cpu.pc);
            }
            *count += 1;
        }
        if !name.starts_with('@') {
            self.samples.entry(name).or_insert(op);
            *self.instructions.entry(name).or_default() += 1;
        }
    }

    fn pc(&self, name: &str) -> u32 {
        if self.instructions.get(name).copied().unwrap_or(0) & 1 == 0 {
            PC
        } else {
            PC + 2
        }
    }

    fn finish(self) {
        let mut missing = false;
        for (names, count) in [(I, 40), (M, 8), (C, 27)] {
            assert_eq!(names.split_whitespace().count(), count);
            for name in names.split_whitespace() {
                if !self.instructions.contains_key(name) {
                    eprintln!("missing {name}");
                    missing = true;
                }
            }
        }
        for (name, count) in &self.instructions {
            println!("instructions {name} {count}");
        }
        for (name, op) in &self.samples {
            println!("samples {name} {op}");
        }
        for (name, count) in &self.classes {
            println!("classes {name} {count}");
        }
        for (name, count) in &self.failures {
            println!("failures {name} {count}");
        }
        if missing || !self.failures.is_empty() || self.classes.values().sum::<usize>() != 65536 {
            std::process::exit(1);
        }
    }
}

fn regs() -> Regs {
    std::array::from_fn(|i| if i == 0 { 0 } else { DATA + i as u32 * 16 })
}

fn sx(x: u32, bits: u32) -> u32 {
    (((x << (32 - bits)) as i32) >> (32 - bits)) as u32
}

// Bits listed from the immediate's least significant bit to its most significant.
fn gather(h: u32, fields: &[u32]) -> u32 {
    fields
        .iter()
        .enumerate()
        .map(|(i, b)| ((h >> b) & 1) << i)
        .sum()
}

fn compressed(t: &mut Suite) {
    for h in 0..=65535u32 {
        // Fetch across a line boundary. Distinguish a halfword fetch from a
        // longer prefix using a nonzero sentinel in the following halfword.
        let full = h | 0xa55a_0000;
        t.cpu.pc = PC;
        t.cpu.write_memory(PC, &full.to_le_bytes()).unwrap();
        assert_eq!(t.cpu.fetch().unwrap().0, if h & 3 == 3 { full } else { h });
        if h & 3 == 3 {
            // A 32-bit or longer prefix isn't a complete compressed instruction.
            let kind = if h & 31 != 31 {
                "prefix32"
            } else if h & 63 == 31 {
                "prefix48"
            } else if h & 127 == 63 {
                "prefix64"
            } else if (h >> 12) & 7 != 7 {
                "prefix80-176"
            } else {
                "prefix192+"
            };
            *t.classes.entry(kind).or_default() += 1;
            continue;
        }
        let mut r = regs();
        let d = (h >> 7 & 31) as usize;
        let b = (h >> 2 & 31) as usize;
        let x = 8 + (d & 7);
        let y = 8 + (b & 7);
        let high = h >> 12 & 1;
        let imm = sx(high << 5 | b as u32, 6);
        let offset = gather(h, &[6, 10, 11, 12, 5]) << 2;
        let jump = sx(gather(h, &[3, 4, 5, 11, 2, 7, 6, 9, 10, 8, 12]) << 1, 12);
        let branch = sx(gather(h, &[3, 4, 10, 11, 2, 5, 6, 12]) << 1, 9);
        let hint = ("@hint", Effect::None);
        let reserved = ("@reserved", Trap(2));
        let (name, effect) = match (h & 3, h >> 13) {
            (0, 0) if h >> 5 == 0 => reserved,
            (0, 0) => (
                "c.addi4spn",
                Reg(y, r[2] + (gather(h, &[6, 5, 11, 12, 7, 8, 9, 10]) << 2)),
            ),
            (0, 2) => ("c.lw", Load(y, r[x] + offset, WORD)),
            (0, 6) => ("c.sw", Store(r[x] + offset, r[y])),
            (0, 4) => ("@other-extension", Trap(2)),
            (1, 0) if h == 1 => ("c.nop", Effect::None),
            (1, 0) if d == 0 || imm == 0 => hint,
            (1, 0) => ("c.addi", Reg(d, r[d].wrapping_add(imm))),
            (1, 1) => ("c.jal", Jump(1, t.pc("c.jal").wrapping_add(jump))),
            (1, 2) if d == 0 => hint,
            (1, 2) => ("c.li", Reg(d, imm)),
            (1, 3) if imm == 0 => reserved,
            (1, 3) if d == 0 => hint,
            (1, 3) if d == 2 => (
                "c.addi16sp",
                Reg(
                    2,
                    r[2].wrapping_add(sx(gather(h, &[6, 2, 5, 3, 4, 12]) << 4, 10)),
                ),
            ),
            (1, 3) => ("c.lui", Reg(d, imm << 12)),
            (1, 4) => match h >> 10 & 3 {
                0 | 1 if high == 1 => ("@custom", Trap(2)),
                0 | 1 if b == 0 => hint,
                0 => ("c.srli", Reg(x, r[x] >> b)),
                1 => ("c.srai", Reg(x, ((r[x] as i32) >> b) as u32)),
                2 => ("c.andi", Reg(x, r[x] & imm)),
                _ if high == 1 => ("@other-extension", Trap(2)),
                _ => match h >> 5 & 3 {
                    0 => ("c.sub", Reg(x, r[x].wrapping_sub(r[y]))),
                    1 => ("c.xor", Reg(x, r[x] ^ r[y])),
                    2 => ("c.or", Reg(x, r[x] | r[y])),
                    _ => ("c.and", Reg(x, r[x] & r[y])),
                },
            },
            (1, 5) => ("c.j", Jump(0, t.pc("c.j").wrapping_add(jump))),
            (1, 6 | 7) => {
                let eq = h >> 13 == 6;
                let name = if eq { "c.beqz" } else { "c.bnez" };
                let target = t.pc(name).wrapping_add(branch);
                t.check(name, h, r, if eq { Effect::None } else { Jump(0, target) });
                r[x] = 0;
                (
                    name,
                    if eq {
                        Jump(0, t.pc(name).wrapping_add(branch))
                    } else {
                        Effect::None
                    },
                )
            }
            (2, 0) if high == 1 => ("@custom", Trap(2)),
            (2, 0) if d == 0 || b == 0 => hint,
            (2, 0) => ("c.slli", Reg(d, r[d] << b)),
            (2, 2) if d == 0 => reserved,
            (2, 2) => (
                "c.lwsp",
                Load(d, r[2] + (gather(h, &[4, 5, 6, 12, 2, 3]) << 2), WORD),
            ),
            (2, 4) => match (high, d, b) {
                (0, 0, 0) => reserved,
                (1, 0, 0) => ("c.ebreak", Trap(3)),
                (0, _, 0) => ("c.jr", Jump(0, r[d])),
                (1, _, 0) => ("c.jalr", Jump(1, r[d])),
                (_, 0, _) => hint,
                (0, _, _) => ("c.mv", Reg(d, r[b])),
                _ => ("c.add", Reg(d, r[d].wrapping_add(r[b]))),
            },
            (2, 6) => (
                "c.swsp",
                Store(r[2] + (gather(h, &[9, 10, 11, 12, 7, 8]) << 2), r[b]),
            ),
            _ => ("@floating", Trap(2)),
        };
        *t.classes
            .entry(name.strip_prefix('@').unwrap_or("instruction"))
            .or_default() += 1;
        t.check(name, h, r, effect);
    }
}

const EDGE: [u32; 14] = [
    0,
    1,
    2,
    15,
    16,
    31,
    32,
    33,
    0x7fff_ffff,
    0x8000_0000,
    0x8000_0001,
    0xffff_fffe,
    0xffff_ffff,
    0xaaaa_5555,
];

fn alu(t: &mut Suite) {
    let mut seed = 0x32c0_ffeeu32;
    let mut random = || {
        seed ^= seed << 13;
        seed ^= seed >> 17;
        seed ^= seed << 5;
        seed
    };
    let pairs = EDGE
        .into_iter()
        .flat_map(|a| EDGE.into_iter().map(move |b| (a, b)))
        .chain((0..10000).map(|_| (random(), random())));
    for (a, b) in pairs {
        let mut r = regs();
        r[1] = a;
        r[2] = b;
        register_alu(t, r, 3, 1, 2);
    }
    // Every rd,rs1,rs2 permutation including x0, identical operands and
    // aliasing between a source and the destination.
    let r = std::array::from_fn(|i| (i as u32).wrapping_mul(0x9e37_79b9));
    for d in 0..32 {
        for x in 0..32 {
            for y in 0..32 {
                register_alu(t, r, d, x, y);
            }
        }
    }
}

fn register_alu(t: &mut Suite, r: Regs, d: usize, rs1: usize, rs2: usize) {
    let (a, b) = (r[rs1], r[rs2]);
    let (x, y) = (a as i32, b as i32);
    let products = [
        ("mul", a.wrapping_mul(b)),
        ("mulh", ((x as i64 * y as i64) >> 32) as u32),
        ("mulhsu", ((x as i64 * b as i64) >> 32) as u32),
        ("mulhu", ((a as u64 * b as u64) >> 32) as u32),
        (
            "div",
            if b == 0 {
                u32::MAX
            } else {
                x.wrapping_div(y) as u32
            },
        ),
        ("divu", a.checked_div(b).unwrap_or(u32::MAX)),
        ("rem", if b == 0 { a } else { x.wrapping_rem(y) as u32 }),
        ("remu", a.checked_rem(b).unwrap_or(a)),
    ];
    let base = [
        ("add", a.wrapping_add(b)),
        ("sll", a.wrapping_shl(b)),
        ("slt", u32::from(x < y)),
        ("sltu", u32::from(a < b)),
        ("xor", a ^ b),
        ("srl", a.wrapping_shr(b)),
        ("or", a | b),
        ("and", a & b),
    ];
    let rr = (rs2 as u32) << 20 | (rs1 as u32) << 15 | (d as u32) << 7 | 0x33;
    for (f, (name, v)) in base.into_iter().chain(products).enumerate() {
        let op = rr | ((f as u32 & 7) << 12) | ((f as u32 >> 3) << 25);
        t.check(name, op, r, Reg(d, v));
    }
    t.check("sub", rr | 1 << 30, r, Reg(d, a.wrapping_sub(b)));
    t.check(
        "sra",
        rr | 1 << 30 | 5 << 12,
        r,
        Reg(d, x.wrapping_shr(b) as u32),
    );
}

fn immediates(t: &mut Suite) {
    let ri = 1 << 15 | 3 << 7 | 0x13;
    for a in EDGE {
        let mut r = regs();
        r[1] = a;
        for field in 0..4096 {
            let v = sx(field, 12);
            for (f, name, want) in [
                (0, "addi", a.wrapping_add(v)),
                (2, "slti", u32::from((a as i32) < (v as i32))),
                (3, "sltiu", u32::from(a < v)),
                (4, "xori", a ^ v),
                (6, "ori", a | v),
                (7, "andi", a & v),
            ] {
                t.check(name, field << 20 | f << 12 | ri, r, Reg(3, want));
            }
        }
        for s in 0..32 {
            t.check("slli", s << 20 | 1 << 12 | ri, r, Reg(3, a << s));
            t.check("srli", s << 20 | 5 << 12 | ri, r, Reg(3, a >> s));
            t.check(
                "srai",
                1 << 30 | s << 20 | 5 << 12 | ri,
                r,
                Reg(3, ((a as i32) >> s) as u32),
            );
        }
    }
    let r = regs();
    for field in 0..(1 << 20) {
        let upper = field << 12;
        t.check("lui", upper | 3 << 7 | 0x37, r, Reg(3, upper));
        t.check(
            "auipc",
            upper | 3 << 7 | 0x17,
            r,
            Reg(3, t.pc("auipc").wrapping_add(upper)),
        );
    }
}

fn transfers(t: &mut Suite) {
    let mut r = regs();
    for delta in (-4096i32..=4094).step_by(2) {
        let z = delta as u32;
        let branch = (z >> 12 & 1) << 31
            | (z >> 5 & 63) << 25
            | 2 << 20
            | 1 << 15
            | (z >> 1 & 15) << 8
            | (z >> 11 & 1) << 7
            | 0x63;
        for (a, b) in [(0, 0), (0, 1), (1, 0), (u32::MAX, 1), (0, 0x8000_0000)] {
            r[1] = a;
            r[2] = b;
            let less = (a as i32) < (b as i32);
            for (f, name, take) in [
                (0, "beq", a == b),
                (1, "bne", a != b),
                (4, "blt", less),
                (5, "bge", !less),
                (6, "bltu", a < b),
                (7, "bgeu", a >= b),
            ] {
                let effect = if take {
                    Jump(0, t.pc(name).wrapping_add(z))
                } else {
                    Effect::None
                };
                t.check(name, branch | f << 12, r, effect);
            }
        }
    }
    for delta in (-1_048_576i32..=1_048_574).step_by(2) {
        let z = delta as u32;
        let jal = (z >> 20 & 1) << 31
            | (z >> 1 & 1023) << 21
            | (z >> 11 & 1) << 20
            | (z & 0xff000)
            | 1 << 7
            | 0x6f;
        t.check("jal", jal, r, Jump(1, t.pc("jal").wrapping_add(z)));
    }
    for field in 0..4096 {
        for base in [PC, PC + 1, 0, u32::MAX] {
            r[1] = base;
            t.check(
                "jalr",
                field << 20 | 1 << 15 | 1 << 7 | 0x67,
                r,
                Jump(1, base.wrapping_add(sx(field, 12)) & !1),
            );
        }
    }
}

fn memory(t: &mut Suite) {
    let mut r = regs();
    r[2] = 0x40af_5081;
    for field in 0..4096 {
        let load = field << 20 | 1 << 15 | 3 << 7 | 3;
        let store = (field >> 5) << 25 | 2 << 20 | 1 << 15 | (field & 31) << 7 | 0x23;
        for lane in 0..4 {
            r[1] = (DATA + lane).wrapping_sub(sx(field, 12));
            let bits = WORD >> (lane * 8);
            for (f, name, width) in [
                (0, "lb", 8),
                (1, "lh", 16),
                (2, "lw", 32),
                (4, "lbu", 8),
                (5, "lhu", 16),
            ] {
                if (lane * 8) % width != 0 {
                    continue;
                }
                let mask = u32::MAX >> (32 - width);
                let value = if f < 4 { sx(bits, width) } else { bits & mask };
                t.check(name, load | f << 12, r, Load(3, DATA, value));
                if f < 3 {
                    let mask = mask << (lane * 8);
                    let value = (WORD & !mask) | ((r[2] << (lane * 8)) & mask);
                    t.check(
                        ["sb", "sh", "sw"][f as usize],
                        store | f << 12,
                        r,
                        Store(DATA, value),
                    );
                }
            }
        }
    }
    for pred_succ in 0..256 {
        t.check("fence", pred_succ << 20 | 0x0f, r, Effect::None);
    }
    t.check("fence", 0x8330_000f, r, Effect::None); // FENCE.TSO
    t.cpu.pc = PC | 1;
    assert!(matches!(t.cpu.fetch(),Err(SimError::Trap(trap)) if trap.cause==0));
    t.check("ecall", 0x73, r, Trap(11));
    t.check("ebreak", 0x0010_0073, r, Trap(3));
}

fn main() {
    let mut t = Suite::new();
    compressed(&mut t);
    alu(&mut t);
    immediates(&mut t);
    transfers(&mut t);
    memory(&mut t);
    t.finish();
}
