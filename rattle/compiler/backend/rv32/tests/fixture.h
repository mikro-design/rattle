#include <stdint.h>

static int fixture_test(void)
{
    static const struct {
        uint32_t available, reserve;
        uint16_t count, unit;
        uint32_t expected;
    } cases[] = {
        {50, 10, 4, 10, 1},
        {49, 10, 4, 10, 0},
        {3, 4, 1, 1, 0},
        {0xffffffff, 131070, 65535, 65535, 1},
        {0xffffffff, 131071, 65535, 65535, 0},
        {0, 0, 0, 0, 1},
        {0, 1, 0, 65535, 0},
        {0xffffffff, 0xffffffff, 65535, 0, 1},
        {0xffffffff, 0xffffffff, 1, 1, 0},
        {4294836224u, 0, 65535, 65535, 0},
    };
    for (unsigned i = 0; i < sizeof(cases) / sizeof(cases[0]); ++i) {
        if (fits_budget(cases[i].available, cases[i].reserve,
                        cases[i].count, cases[i].unit) != cases[i].expected)
            return 1;
    }
    return 0;
}
