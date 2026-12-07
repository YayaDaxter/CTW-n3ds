/* carradio.h - which extra radio station a car plays by itself: the pure choice (no 3DS, no game memory), used by
 * music.c (music_vehicle_radio) and by the host test engine/tools/carradio_test.c.
 *
 * The table (test33, the user's wish): the gangs' cars play their genre, other cars go by type.  A station takes
 * part when its file is loaded; the rules for everything the table does not name (test45):
 *   - an extra station that no group names (a file added later, a43.ctwa ...) joins every "open" group (the groups
 *     by car type) and the rule for cars of no group - so a new station turns up in cars without a table change;
 *     the gangs' groups stay their genre;
 *   - a group none of whose stations is loaded (only part of the stations installed) falls back to the rule for
 *     cars of no group: any loaded station, CAR_OTHER_PCT;
 *   - a station whose file is missing or failed is never chosen. */
#ifndef CARRADIO_H
#define CARRADIO_H

#include "radiox.h"

/* model ids (eVehicleId, the game's vehicle info table), chance in %, files to choose from; open = 1: stations
 * that no group names are candidates here too */
typedef struct CarGroup { unsigned char pct, open, files[4], models[24]; } CarGroup;
static const CarGroup car_groups[] = {
    {65, 0, {36, 39},     {74, 88, 94}},                                  /* Jamaicans: Massive B, IF99 */
    {70, 0, {38},         {78}},                                          /* Russians: Vladivostok FM */
    {60, 0, {31, 32},     {70, 75, 80, 96, 100, 101}},                    /* Triads: Chinese, DFA */
    {50, 0, {37, 32},     {76}},                                          /* Koreans: EBM, DFA */
    {50, 0, {42, 40},     {77, 82}},                                      /* Mafia: JNR, The Journey */
    {50, 0, {41, 39},     {79, 81}},                                      /* Spanish Lords: The Classics, IF99 */
    {50, 0, {41, 33},     {69}},                                          /* Afro-Americans: The Classics, Khalil */
    {50, 0, {30, 34},     {73}},                                          /* Irish: Anvil, Tortoise */
    {60, 0, {30},         {12, 71, 91, 93, 97, 87}},                      /* Angels of Death bikes: Anvil */
    {35, 1, {32, 37, 41}, {16, 17, 20, 28, 29, 30, 31, 32, 41, 57, 61, 89, 98, 68, 83, 84}},   /* sports */
    {35, 1, {42, 40, 31}, {0, 21, 23, 58, 63, 64, 66, 67}},               /* luxury */
    {35, 1, {39, 30, 34}, {2, 5, 59, 60, 62, 85}},                        /* muscle */
    {30, 1, {38, 35, 39}, {9, 10, 13, 15, 19, 25, 26, 33, 40, 42, 46, 47, 48, 49, 50, 52, 53, 54, 55, 56, 72, 90, 92, 102}},
    {50, 1, {40, 34},     {65}},                                          /* hearse */
    {35, 1, {40, 32},     {11, 35, 39, 43, 44, 99}},                      /* boats */
};
#define CAR_NGROUPS ((int)(sizeof car_groups / sizeof car_groups[0]))
#define CAR_OTHER_PCT 25                         /* a car of no group that has a radio: any extra station */

/* the group of a model, -1 = none (a model list ends at its first 0 after the first entry) */
static inline int carradio_group(unsigned model)
{
    for (int g = 0; g < CAR_NGROUPS; g++)
        for (int k = 0; k < 24 && (k == 0 || car_groups[g].models[k]); k++)
            if (car_groups[g].models[k] == model)
                return g;
    return -1;
}

/* 1 = some group names file 'id' */
static inline int carradio_listed(int id)
{
    for (int g = 0; g < CAR_NGROUPS; g++)
        for (int f = 0; f < 4 && car_groups[g].files[f]; f++)
            if (car_groups[g].files[f] == id)
                return 1;
    return 0;
}

/* The roll for one car.  ids[0..n-1] = the file number (30..49) of extra station 1..n, 0 = that station cannot
 * play (file missing or failed).  Returns the station (1..n) the car plays by itself, 0 = its own. */
static inline int carradio_pick(unsigned model, const unsigned char *ids, int n, unsigned long *seed)
{
    int c[4 + RADIOX_MAX], nc = 0;
    if (n <= 0 || model == 3)                    /* (3: the police helicopter) */
        return 0;
    if (n > RADIOX_MAX)
        n = RADIOX_MAX;
    int g = carradio_group(model);
    if (g >= 0) {
        const CarGroup *cg = &car_groups[g];
        for (int f = 0; f < 4 && cg->files[f]; f++)
            for (int i = 0; i < n; i++)
                if (ids[i] == cg->files[f])
                    c[nc++] = i + 1;
        if (cg->open)
            for (int i = 0; i < n; i++)
                if (ids[i] && !carradio_listed(ids[i]))
                    c[nc++] = i + 1;
        if (nc) {
            if ((int)(radiox_rand(seed) % 100) >= cg->pct)
                return 0;
            return c[radiox_rand(seed) % (unsigned long)nc];
        }
    }
    for (int i = 0; i < n; i++)                  /* no group, or none of the group's stations loaded */
        if (ids[i])
            c[nc++] = i + 1;
    if (!nc || (int)(radiox_rand(seed) % 100) >= CAR_OTHER_PCT)
        return 0;
    return c[radiox_rand(seed) % (unsigned long)nc];
}

#endif
