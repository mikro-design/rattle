#include "lib.h"
#include "abi.h"
#include "fixture.h"

static uint32_t state = 0x32c0ffee;

static uint32_t next(void)
{
    state ^= state << 13;
    state ^= state >> 17;
    state ^= state << 5;
    return state;
}

int test(void)
{
    if (fixture_test()) return 1;
    for (int i = 0; i < 100000; ++i) {
        uint32_t available = next();
        uint32_t reserve = next();
        uint16_t count = next();
        uint16_t unit = next();
        uint64_t total = reserve + (uint64_t)count * unit;
        if (fits_budget(available, reserve, count, unit) != (total <= available)) return 2;
    }
    if (zero() != 0x9876f800 || one(-127) != -127 || word() != UINT32_MAX) return 3;
    if (eight(1,2,3,4,5,6,7,8) != 8 || nine(1,2,3,4,5,6,7,8,-999) != -999) return 4;
    if (twelve(1,2,3,4,5,6,7,8,9,10,11,12) != 12) return 5;
    if (nested(0xfee1deaf) != (2 ^ 0x9876f800)) return 6;
    if (wrap(255, 3) != 2 || narrow(301) != 255 || narrow(37) != 37) return 7;
    if (sdiv(-13, 3) != -4 || sdiv(2, 0) != 0 || urem(UINT32_MAX, 7) != 3) return 8;
    if (shr(-9) != -2 || choose(1) != 2 || choose(2) != 4 || choose(3) != 0) return 9;
    if (call_nine(-300) != -300 || call_one(-1) != -1) return 10;
    if (sdiv(-10, -1) != 1 || urem(123, 0) != 123) return 11;
    for (unsigned x = 0; x < 256; ++x) {
        if (choose(x) != (x == 1 ? 2u : x == 2 ? 4u : 0u)) return 12;
    }
    return 0;
}
