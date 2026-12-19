// Test-only strong definitions replace weak Rattle callees in the second link.
#include "abi.h"

static void check_stack(void)
{
    uintptr_t p;
    __asm__ volatile ("mv %0, sp" : "=r"(p));
    if (p & 15) __builtin_trap();
}

uint32_t zero(void) { check_stack(); return 0x9876f800; }
int32_t one(int8_t x) { check_stack(); return x; }

#define EIGHT uint32_t a, uint32_t b, uint32_t c, uint32_t d, \
              uint32_t e, uint32_t f, uint32_t g, uint32_t h
uint32_t eight(EIGHT)
{
    check_stack();
    if (a != 1 || b != 2 || c != 3 || d != 4 || e != 5 || f != 6 || g != 7 || h != 8)
        __builtin_trap();
    return 8;
}

int16_t nine(EIGHT, int16_t i)
{
    eight(a,b,c,d,e,f,g,h);
    return i;
}

uint32_t twelve(EIGHT, uint32_t i, uint32_t j, uint32_t k, uint32_t l)
{
    eight(a,2,c,d,e,f,g,h);
    if (i != 9 || j != 10 || k != 11 || (l != 12 && l != 0x9876f800)) __builtin_trap();
    return b ^ 2 ^ l;
}
