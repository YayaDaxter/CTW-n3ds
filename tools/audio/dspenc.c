/* dspenc - PCM16 (stdin, interleaved) -> CTWA stream file of DSP-ADPCM blocks (played by the 3DS DSP, NDSP).
 *
 *   ffmpeg ... -f s16le - | dspenc CHANNELS RATE LOOP OUT.ctwa
 *
 * DSP-ADPCM: frames of 8 bytes = header (predictor << 4 | scale) + 14 4-bit samples;
 *   s = clamp(((n << scale) << 11 + c1 * h1 + c2 * h2 + 1024) >> 11).
 * One fixed set of 8 predictor pairs (the MS-ADPCM set at 11 fractional bits, plus one); every frame tries all
 * predictors and scales against the real decoder and keeps the best.
 * File: 64-byte header {'CTWA', version 1, rate, channels, samples, block_frames, nblocks, loop, s16 coefs[16]},
 * then nblocks blocks: 16 bytes {per channel s16 hist1, hist2} + per channel block_frames * 8 bytes.  A block can be
 * started on its own (its history is in its header) - the player seeks by blocks. */
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#ifdef _WIN32
#include <fcntl.h>                       /* Windows: stdin is a text stream unless told otherwise */
#include <io.h>
#endif

#define BF 1024                          /* frames per block and channel: 14336 samples */
static int16_t coefs[16] = {0, 0, 2048, 0, 4096, -2048, 1536, 512, 1920, 0, 3680, -1664, 3136, -1856, 3800, -1800};

/* Per-file predictors: the least-squares predictor of every 14-sample frame (weighted by its energy), grouped into 8
 * by k-means (the fixed set above is the start); predictor 0 stays (0, 0) for silence and noise. */
static void fit_coefs(const int16_t *pcm, uint32_t samples, int ch)
{
    uint32_t nfr = samples / 14;
    double *fa = malloc(sizeof(double) * nfr * ch), *fb = malloc(sizeof(double) * nfr * ch), *fw = malloc(sizeof(double) * nfr * ch);
    uint32_t n = 0;
    for (int c = 0; c < ch; c++)
        for (uint32_t f = 1; f < nfr; f++) {
            double r11 = 0, r22 = 0, r12 = 0, r01 = 0, r02 = 0, e = 0;
            for (int i = 0; i < 14; i++) {
                uint32_t k = f * 14 + i;
                double x = pcm[k * ch + c], x1 = pcm[(k - 1) * ch + c], x2 = pcm[(k - 2) * ch + c];
                r11 += x1 * x1; r22 += x2 * x2; r12 += x1 * x2; r01 += x * x1; r02 += x * x2; e += x * x;
            }
            double det = r11 * r22 - r12 * r12;
            if (e < 14 * 64.0 || det < 1e-3)
                continue;
            double a = (r01 * r22 - r02 * r12) / det, b = (r02 * r11 - r01 * r12) / det;
            if (a > 3.9 || a < -3.9 || b > 1.9 || b < -1.9)
                continue;
            fa[n] = a; fb[n] = b; fw[n] = e; n++;
        }
    double ca[8], cb[8];
    for (int k = 0; k < 8; k++) { ca[k] = coefs[2 * k] / 2048.0; cb[k] = coefs[2 * k + 1] / 2048.0; }
    for (int it = 0; it < 20 && n; it++) {
        double sa[8] = {0}, sb[8] = {0}, sw[8] = {0};
        for (uint32_t i = 0; i < n; i++) {
            int best = 1; double bd = 1e30;
            for (int k = 1; k < 8; k++) {
                double d = (fa[i] - ca[k]) * (fa[i] - ca[k]) + (fb[i] - cb[k]) * (fb[i] - cb[k]);
                if (d < bd) { bd = d; best = k; }
            }
            double w = fw[i] > 1e12 ? 1e12 : fw[i];
            sa[best] += fa[i] * w; sb[best] += fb[i] * w; sw[best] += w;
        }
        for (int k = 1; k < 8; k++)
            if (sw[k] > 0) { ca[k] = sa[k] / sw[k]; cb[k] = sb[k] / sw[k]; }
    }
    for (int k = 1; k < 8; k++) {
        double a = ca[k] * 2048, b = cb[k] * 2048;
        coefs[2 * k] = (int16_t)(a > 32767 ? 32767 : a < -32768 ? -32768 : a);
        coefs[2 * k + 1] = (int16_t)(b > 32767 ? 32767 : b < -32768 ? -32768 : b);
    }
    free(fa); free(fb); free(fw);
}

static inline int clamp16(int v) { return v < -32768 ? -32768 : v > 32767 ? 32767 : v; }

static void enc_frame(const int16_t *x, int n, int *h1, int *h2, uint8_t *out)
{
    long long best = -1;
    int bp = 0, bs = 0;
    uint8_t bn[14];
    int bh1 = 0, bh2 = 0;
    for (int p = 0; p < 8; p++) {
        int c1 = coefs[p * 2], c2 = coefs[p * 2 + 1];
        for (int sc = 0; sc < 16; sc++) {
            int a1 = *h1, a2 = *h2;
            long long err = 0;
            uint8_t nib[14];
            for (int i = 0; i < 14; i++) {
                int xi = i < n ? x[i] : 0;
                int pred = c1 * a1 + c2 * a2;
                int d = (xi << 11) - pred;
                int q = (d >= 0 ? d + (1 << (10 + sc)) : d - (1 << (10 + sc))) >> (11 + sc);
                if (q > 7) q = 7;
                if (q < -8) q = -8;
                int r = clamp16(((q << sc) * 2048 + pred + 1024) >> 11);
                err += (long long)(xi - r) * (xi - r);
                if (best >= 0 && err >= best) break;
                nib[i] = (uint8_t)(q & 15);
                a2 = a1;
                a1 = r;
            }
            if (best < 0 || err < best) {
                best = err; bp = p; bs = sc;
                memcpy(bn, nib, 14);
                bh1 = a1; bh2 = a2;
            }
        }
    }
    out[0] = (uint8_t)(bp << 4 | bs);
    for (int i = 0; i < 7; i++)
        out[1 + i] = (uint8_t)(bn[i * 2] << 4 | bn[i * 2 + 1]);
    *h1 = bh1;
    *h2 = bh2;
}

int main(int argc, char **argv)
{
    if (argc != 5) { fprintf(stderr, "usage: dspenc CHANNELS RATE LOOP OUT\n"); return 1; }
    int ch = atoi(argv[1]), rate = atoi(argv[2]), loop = atoi(argv[3]);
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);  /* else the C library drops every 0x0D 0x0A pair's 0x0D and stops at 0x1A */
#endif
    size_t cap = 1 << 24, len = 0;
    int16_t *pcm = malloc(cap * 2);
    for (;;) {
        if (len == cap) { cap *= 2; pcm = realloc(pcm, cap * 2); }
        size_t got = fread(pcm + len, 2, cap - len, stdin);
        if (!got) break;
        len += got;
    }
    uint32_t samples = (uint32_t)(len / ch);
    if (samples > 64)
        fit_coefs(pcm, samples, ch);
    uint32_t spb = BF * 14, nblocks = (samples + spb - 1) / spb;
    FILE *f = fopen(argv[4], "wb");
    if (!f) { perror("out"); return 1; }
    uint32_t hdr[8] = {0x41575443u, 1, (uint32_t)rate, (uint32_t)ch, samples, BF, nblocks, (uint32_t)loop};
    fwrite(hdr, 4, 8, f);
    fwrite(coefs, 2, 16, f);
    int h1[2] = {0, 0}, h2[2] = {0, 0};
    uint8_t *blk = malloc(16 + 2 * BF * 8);
    int16_t tmp[14];
    for (uint32_t b = 0; b < nblocks; b++) {
        memset(blk, 0, 16 + 2 * BF * 8);
        for (int c = 0; c < ch; c++) {
            int16_t hh[2] = {(int16_t)h1[c], (int16_t)h2[c]};
            memcpy(blk + 4 * c, hh, 4);
            for (int fr = 0; fr < BF; fr++) {
                uint32_t s0 = b * spb + fr * 14;
                int n = 0;
                for (int i = 0; i < 14; i++)
                    if (s0 + i < samples) { tmp[i] = pcm[(s0 + i) * ch + c]; n = i + 1; }
                    else tmp[i] = 0;
                enc_frame(tmp, n, &h1[c], &h2[c], blk + 16 + c * BF * 8 + fr * 8);
            }
        }
        fwrite(blk, 1, 16 + ch * BF * 8, f);
    }
    fclose(f);
    fprintf(stderr, "%s: %u samples, %d ch, %d Hz, %u blocks\n", argv[4], samples, ch, rate, nblocks);
    return 0;
}
