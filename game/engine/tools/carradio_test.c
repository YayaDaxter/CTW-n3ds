/* carradio_test.c - host test of the cars' own extra radio station (port3ds/source/carradio.h).
 *     cc -Wall -I game/port3ds/source -o /tmp/carradio_test game/engine/tools/carradio_test.c && /tmp/carradio_test
 * Rolls every vehicle model many times with different sets of loaded stations and checks the rules of carradio.h. */
#include <stdio.h>
#include <string.h>
#include "carradio.h"

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; printf("FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)
#define ROLLS 4000
#define NMODEL 110

/* count[m][k]: how often model m got station k (0 = its own) */
static int count[NMODEL][RADIOX_MAX + 1];

static void roll_all(const unsigned char *ids, int n)
{
    unsigned long seed = 12345;
    memset(count, 0, sizeof count);
    for (int m = 0; m < NMODEL; m++)
        for (int r = 0; r < ROLLS; r++) {
            int x = carradio_pick((unsigned)m, ids, n, &seed);
            CHECK(x >= 0 && x <= n, "model %d: station %d out of range (n %d)", m, x, n);
            if (x >= 0 && x <= n) {
                CHECK(!x || ids[x - 1], "model %d: station %d has no file", m, x);
                count[m][x]++;
            }
        }
}

static int in_group(int g, int id)
{
    for (int f = 0; f < 4 && car_groups[g].files[f]; f++)
        if (car_groups[g].files[f] == id)
            return 1;
    return 0;
}

int main(void)
{
    /* the table itself: no model in two groups, every file in the station range */
    for (int m = 0; m < 256; m++) {
        int hits = 0;
        for (int g = 0; g < CAR_NGROUPS; g++)
            for (int k = 0; k < 24 && (k == 0 || car_groups[g].models[k]); k++)
                hits += car_groups[g].models[k] == m;
        CHECK(hits <= 1, "model %d is in %d groups", m, hits);
    }
    for (int g = 0; g < CAR_NGROUPS; g++)
        for (int f = 0; f < 4 && car_groups[g].files[f]; f++)
            CHECK(car_groups[g].files[f] >= RADIOX_FIRST && car_groups[g].files[f] < RADIOX_FIRST + RADIOX_MAX,
                  "group %d: file %d", g, car_groups[g].files[f]);

    /* 1. the test44 set a30..a42: every station is named by a group and comes up in some car; a group's cars only
     *    play the group's stations; the share of "own station" is about 100 - pct */
    unsigned char ids[RADIOX_MAX];
    int n = 13;
    for (int i = 0; i < n; i++)
        ids[i] = (unsigned char)(30 + i);
    for (int i = 0; i < n; i++)
        CHECK(carradio_listed(ids[i]), "a%d is in no group", ids[i]);
    roll_all(ids, n);
    for (int k = 1; k <= n; k++) {
        int grp = 0, any = 0;
        for (int m = 0; m < NMODEL; m++)
            if (count[m][k]) {
                any++;
                grp += carradio_group((unsigned)m) >= 0;
            }
        CHECK(grp > 0, "a%d comes up in no group's car", ids[k - 1]);
        printf("a%d: in %d models (%d of them in a group)\n", ids[k - 1], any, grp);
    }
    for (int m = 0; m < NMODEL; m++) {
        int g = carradio_group((unsigned)m), pct = g >= 0 ? car_groups[g].pct : CAR_OTHER_PCT, got = ROLLS - count[m][0];
        if (m == 3) {
            CHECK(got == 0, "the police helicopter got a station");
            continue;
        }
        CHECK(got > ROLLS * (pct - 4) / 100 && got < ROLLS * (pct + 4) / 100, "model %d: %d of %d rolls, want %d%%", m, got, ROLLS, pct);
        for (int k = 1; k <= n && g >= 0; k++)
            CHECK(!count[m][k] || in_group(g, ids[k - 1]), "model %d (group %d) played a%d", m, g, ids[k - 1]);
    }

    /* 2. two stations added later (a43, a44): they come up in every open group's cars and in cars of no group,
     *    never in a gang's car; the old stations still come up */
    n = 15;
    ids[13] = 43;
    ids[14] = 44;
    roll_all(ids, n);
    for (int m = 0; m < NMODEL; m++) {
        int g = carradio_group((unsigned)m);
        if (m == 3)
            continue;
        if (g >= 0 && !car_groups[g].open)
            CHECK(!count[m][14] && !count[m][15], "gang model %d played a new station", m);
        else
            CHECK(count[m][14] && count[m][15], "model %d (group %d) never played a new station", m, g);
        if (g >= 0)
            for (int f = 0; f < 4 && car_groups[g].files[f]; f++)
                CHECK(count[m][car_groups[g].files[f] - 30 + 1], "model %d lost a%d", m, car_groups[g].files[f]);
    }

    /* 3. only the PSP stations a30..a35 (no mod): no missing station is chosen (roll_all checks); the Russians'
     *    car (78, Vladivostok FM only) falls back to the rule of cars of no group */
    n = 6;
    roll_all(ids, n);
    {
        int got = ROLLS - count[78][0];
        CHECK(got > ROLLS * (CAR_OTHER_PCT - 4) / 100 && got < ROLLS * (CAR_OTHER_PCT + 4) / 100, "model 78: %d rolls", got);
        CHECK(count[74][0] != ROLLS, "model 74 (Jamaicans, no station of theirs): never an extra station");
        CHECK(count[73][1] && count[73][5] && !count[73][2], "model 73 (Irish): Anvil / Tortoise only");
    }

    /* 4. holes: a36..a42 with a38 failed (0) - never chosen, the others are */
    n = 13;
    for (int i = 0; i < n; i++)
        ids[i] = (unsigned char)(30 + i);
    ids[8] = 0;
    roll_all(ids, n);
    for (int m = 0; m < NMODEL; m++)
        CHECK(!count[m][9], "model %d played the failed station", m);

    /* 5. nothing loaded */
    unsigned long seed = 1;
    CHECK(carradio_pick(13, ids, 0, &seed) == 0, "no stations: 0");
    memset(ids, 0, sizeof ids);
    CHECK(carradio_pick(13, ids, 5, &seed) == 0 && carradio_pick(1, ids, 5, &seed) == 0, "all failed: 0");

    printf(fails ? "%d FAILED\n" : "carradio: all checks passed\n", fails);
    return fails != 0;
}
