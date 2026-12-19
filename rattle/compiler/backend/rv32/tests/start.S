# EmbSim test entry only. The SDK supplies its own stack and startup.
.section .bss
.balign 16
    .skip 4096
stack_top:
.text
.globl _start
_start:
    la sp, stack_top
    li gp, 0x3579
    li tp, 0x2468
    addi sp, sp, -16
    sw sp, 0(sp)
    sw gp, 4(sp)
    sw tp, 8(sp)
    li t0, 0x68b312cf
    sw t0, 12(sp)
    .irp n,0,1,2,3,4,5,6,7,8,9,10,11
    li s\n, 0x5a0+\n
    .endr
    call test
    bnez a0, exit
    li a0, 80
    lw t0, 0(sp)
    bne t0, sp, exit
    lw t0, 4(sp)
    bne t0, gp, exit
    lw t0, 8(sp)
    bne t0, tp, exit
    lw t0, 12(sp)
    li t1, 0x68b312cf
    bne t0, t1, exit
    .irp n,0,1,2,3,4,5,6,7,8,9,10,11
    li t0, 0x5a0+\n
    bne t0, s\n, exit
    .endr
    li a0, 0
exit:
    # EmbSim libgloss semihosting exit, with the test status in a0.
    li a7, 93
    ecall
