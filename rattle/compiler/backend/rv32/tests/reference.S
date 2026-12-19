# Independent 22-byte reference for the budget comparison.
.attribute stack_align, 16
.option rvc
.section .text.fits_budget,"ax",@progbits
.balign 2
.globl fits_budget
.type fits_budget,@function
fits_budget:
    sltu a4,a0,a1
    c.sub a0,a1
    mul a2,a2,a3
    sltu a0,a0,a2
    c.or a0,a4
    xori a0,a0,1
    c.jr ra
.size fits_budget,.-fits_budget
