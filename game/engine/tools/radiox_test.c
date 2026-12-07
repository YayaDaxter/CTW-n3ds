/* radiox_test.c - host test of the extra radio station logic (port3ds/source/radiox.h).
 *     cc -Wall -I game/port3ds/source -o /tmp/radiox_test game/engine/tools/radiox_test.c && /tmp/radiox_test
 * The game is modelled by what its own functions do: cWavStream::StationForward / StationBack step the station
 * index 0..5 with wrap-around (5 = off) whenever radiox says "not handled". */
#include <stdio.h>
#include <stdlib.h>
#include "radiox.h"

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; printf("FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

/* one press on the model: the label of what plays afterwards: 0..4 the game's stations, 5 off, 100+k extra k */
static int press(int dir, int *g, int *x, int n)
{
    if (!radiox_step(dir, *g, x, n))
        *g = (*g + (dir > 0 ? 1 : 5)) % 6;       /* the game's own function */
    CHECK(*x >= 0 && *x <= n, "x out of range: %d (n %d)", *x, n);
    CHECK(*x == 0 || *g == RADIOX_HOST_INDEX, "an extra station without index 4: g %d x %d", *g, *x);
    CHECK(*g >= 0 && *g <= 5, "game index out of range: %d", *g);
    return *x ? 100 + *x : *g;
}

static void test_cycle(void)
{
    for (int n = 0; n <= RADIOX_MAX; n++) {
        int want[6 + RADIOX_MAX], len = 0;
        for (int i = 0; i <= 4; i++)
            want[len++] = i;
        for (int k = 1; k <= n; k++)
            want[len++] = 100 + k;
        want[len++] = 5;
        /* forward, three times round, from every start position */
        for (int start = 0; start < len; start++) {
            int g = want[start] >= 100 ? 4 : want[start], x = want[start] >= 100 ? want[start] - 100 : 0;
            for (int i = 1; i <= 3 * len; i++) {
                int got = press(1, &g, &x, n);
                CHECK(got == want[(start + i) % len], "forward n %d start %d press %d: %d, expected %d", n, start, i, got,
                      want[(start + i) % len]);
            }
            g = want[start] >= 100 ? 4 : want[start];
            x = want[start] >= 100 ? want[start] - 100 : 0;
            for (int i = 1; i <= 3 * len; i++) {
                int got = press(-1, &g, &x, n);
                int e = want[((start - i) % len + len) % len];
                CHECK(got == e, "backward n %d start %d press %d: %d, expected %d", n, start, i, got, e);
            }
            /* forward then backward (and the reverse) is where we were */
            g = want[start] >= 100 ? 4 : want[start];
            x = want[start] >= 100 ? want[start] - 100 : 0;
            press(1, &g, &x, n);
            CHECK(press(-1, &g, &x, n) == want[start], "forward+backward n %d start %d", n, start);
            press(-1, &g, &x, n);
            CHECK(press(1, &g, &x, n) == want[start], "backward+forward n %d start %d", n, start);
        }
    }
    /* no extra stations: never handled, x stays 0 - the game alone */
    for (int g = 0; g <= 5; g++)
        for (int dir = -1; dir <= 1; dir += 2) {
            int x = 0;
            CHECK(radiox_step(dir, g, &x, 0) == 0 && x == 0, "n 0 must leave everything to the game (g %d dir %d)", g, dir);
            x = 7;                               /* garbage in */
            CHECK(radiox_step(dir, g, &x, 0) == 0 && x == 0, "n 0 with a stale selection (g %d dir %d)", g, dir);
        }
    /* a stale or impossible selection never survives */
    for (int n = 1; n <= RADIOX_MAX; n++)
        for (int g = 0; g <= 5; g++)
            for (int x0 = -3; x0 <= n + 3; x0++)
                for (int dir = -1; dir <= 1; dir += 2) {
                    int x = x0, h = radiox_step(dir, g, &x, n);
                    CHECK(x >= 0 && x <= n, "range: n %d g %d x0 %d dir %d -> %d", n, g, x0, dir, x);
                    if (g != RADIOX_HOST_INDEX)
                        CHECK(!h && x == (dir < 0 && g == RADIOX_OFF_INDEX ? n : 0), "g %d must go to the game: n %d x0 %d dir %d -> h %d x %d",
                              g, n, x0, dir, h, x);
                    if (h)
                        CHECK(g == RADIOX_HOST_INDEX, "handled outside index 4");
                }
}

static void test_cars(void)
{
    RadioX s = {0, 0};
    const unsigned long A = 0x02300000ul, B = 0x02310000ul;
    int n = 3;
    /* car A: 4 -> E1 -> E2 */
    CHECK(radiox_press(&s, 1, 4, A, n) == 1 && radiox_in_car(&s, A) == 1, "A E1");
    CHECK(radiox_press(&s, 1, 4, A, n) == 1 && radiox_in_car(&s, A) == 2, "A E2");
    CHECK(radiox_in_car(&s, B) == 0 && radiox_in_car(&s, 0) == 0, "on foot / in B: none");
    /* car B at index 2: a press there is the game's and A keeps E2 */
    CHECK(radiox_press(&s, 1, 2, B, n) == 0 && radiox_in_car(&s, A) == 2 && radiox_in_car(&s, B) == 0, "B press, A kept");
    /* car B reaches index 4 and goes on to E1: now B is the remembered car */
    CHECK(radiox_press(&s, 1, 3, B, n) == 0, "B 3->4 is the game's");
    CHECK(radiox_press(&s, 1, 4, B, n) == 1 && radiox_in_car(&s, B) == 1 && radiox_in_car(&s, A) == 0, "B E1");
    /* back in B: E1 -> station index 4 itself */
    CHECK(radiox_press(&s, -1, 4, B, n) == 1 && radiox_in_car(&s, B) == 0, "B back to 4");
    CHECK(radiox_press(&s, -1, 4, B, n) == 0, "B 4 -> 3 is the game's");
    /* from off backwards: the game steps to 4, the last extra station plays */
    CHECK(radiox_press(&s, -1, 5, A, n) == 0 && radiox_in_car(&s, A) == 3, "A off -> E3");
    CHECK(radiox_press(&s, 1, 4, A, n) == 0 && radiox_in_car(&s, A) == 0, "A E3 -> off is the game's (4 -> 5)");
}

static void test_clock(void)
{
    srand(1);
    for (int i = 0; i < 200000; i++) {
        unsigned long dur = 1 + (unsigned long)rand() % (3 * 3600 * 1000ul);
        unsigned long off = (unsigned long)rand() % dur;
        unsigned long long t0 = 3900000000000ull + (unsigned long long)rand();
        unsigned long long t1 = t0 + (unsigned long long)rand() * 50, d = (unsigned long long)rand() * 40;
        unsigned long p1 = radiox_pos_ms(t1, t0, off, dur), p2 = radiox_pos_ms(t1 + d, t0, off, dur);
        CHECK(p1 < dur && p2 < dur, "position beyond the file");
        CHECK(p2 == (unsigned long)((p1 + d) % dur), "the clock must advance with wall time: %lu + %llu -> %lu (dur %lu)", p1, d, p2, dur);
        CHECK(radiox_pos_ms(t0, t0, off, dur) == off, "start offset");
        CHECK(radiox_pos_ms(t0 - 5, t0, off, dur) == off, "time before the start");
        unsigned long rate = (rand() & 1) ? 32000 : 44100;
        unsigned long long samples = (unsigned long long)dur * rate / 1000 + 1;
        unsigned long nblocks = (unsigned long)((samples + 14335) / 14336);
        unsigned long b = radiox_block(p1, rate, nblocks);
        unsigned long long s = (unsigned long long)p1 * rate / 1000;
        CHECK(b < nblocks, "block beyond the file");
        CHECK((unsigned long long)b * 14336 <= s && s < (unsigned long long)(b + 1) * 14336, "block %lu does not hold sample %llu", b, s);
    }
    CHECK(radiox_pos_ms(123, 0, 5, 0) == 0, "empty file");
    CHECK(radiox_block(1000, 32000, 0) == 0, "no blocks");
    /* 60 days of uptime (beyond 32 bits of milliseconds) */
    unsigned long long t0 = 1000, up = 60ull * 86400 * 1000;
    CHECK(radiox_pos_ms(t0 + up, t0, 0, 1000000) == (unsigned long)(up % 1000000), "long uptime");
    unsigned long seed = 12345, a = radiox_rand(&seed), b = radiox_rand(&seed);
    CHECK(a != b && a <= 0xFFFFFFul && b <= 0xFFFFFFul, "random offsets");
}

int main(void)
{
    test_cycle();
    test_cars();
    test_clock();
    printf(fails ? "%d FAILURES\n" : "radiox: all tests passed\n", fails);
    return fails != 0;
}
