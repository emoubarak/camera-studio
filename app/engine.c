/* Loop engine: one PipeWire filter reads the microphone and plays the loops on the same clock.
 *
 * L is the measured round trip (output + input delay). The whole file rests on one rule:
 *     input  frame n belongs to timeline n - t0          (what the player heard when playing it)
 *     output frame n plays     timeline n - t0 + L       (so that it is heard on time)
 * so layers stack on the grid whatever the headphones' delay, Bluetooth included.
 */
#include <math.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <pthread.h>
#include <pipewire/pipewire.h>
#include <pipewire/filter.h>

#define SR 48000
#define SLOTS 64
#define HIST (1 << 19)          /* input history, 10.9 s */
#define PERF (1 << 19)          /* performance ring (audio file writer), in frames */
#define CH 3                    /* take channels: microphone, second microphone, loops */
#define MAXN 16384              /* largest period PipeWire may hand us */
#define FADE 480                /* seam crossfade, 10 ms */
#define LATE (SR * 3 / 10)      /* a press this late after a loop start still counts for it */
#define MAXF ((int64_t)SR * 240)
#define CALN (SR * 8)
#define CALSTEP 33600           /* 700 ms between calibration chirps */
#define CALCLICKS 10
#define CHIRP 480

enum { EMPTY, REC, READY };
enum { C_REC = 1, C_PLAY, C_STOP, C_CANCEL, C_CAL, C_RESET };

struct layer {
    _Atomic int state; _Atomic int on, mute; _Atomic float vol;
    float *_Atomic buf; _Atomic int64_t len; int64_t off, rs, re, wr; int tailed;
    float gm, gp;
};
struct cmd { int op, slot; int64_t fixed, countin; };

static struct {
    struct pw_thread_loop *loop; struct pw_filter *filter; void *in, *in2, *outl, *outr;
    struct layer l[SLOTS];
    float hist[HIST];
    int64_t n, t0; _Atomic int64_t base, pub_n, pub_t0; _Atomic int playing, rec, lat, armed;
    struct cmd q[32]; _Atomic unsigned qw, qr;
    _Atomic float peak, peak2, loopvol, micvol; _Atomic int monitor, metro, beats, clip; _Atomic float beatlen;
    /* performance */
    float perf[PERF * CH]; _Atomic uint64_t pw, pr; _Atomic int perfon, perfdrop, perfhas, perfpause; FILE *pf; pthread_t pth;
    float x1[MAXN], x2[MAXN];
    _Atomic int64_t perf_first, perf_first_ns, perf_last, perf_last_ns;
    _Atomic int64_t clk_n, clk_ns, clk_n2;               /* input frame clk_n was taken at system time clk_ns (seqlock: clk_n2) */
    /* calibration */
    float *cal; int64_t calstart; _Atomic int calstate; float chirp[CHIRP];
    float gmon, gmet; _Atomic int rate, quantum; int state_err;
} E;

static inline int64_t mod(int64_t a, int64_t b) { a %= b; return a < 0 ? a + b : a; }
static inline float clampf(float x) { float a = fabsf(x); if (a <= .8f) return x;
    float y = .8f + .2f * tanhf((a - .8f) / .2f); return x < 0 ? -y : y; }

static int any_ready(void) {
    for (int i = 0; i < SLOTS; i++) if (E.l[i].state == READY && E.l[i].on) return 1;
    return 0;
}

static void do_cmd(struct cmd *c, int64_t n) {
    int64_t L = E.lat, base = E.base;
    if (c->op == C_PLAY && base > 0 && !E.playing) { E.t0 = n + L; E.playing = 1; }
    else if (c->op == C_STOP) { E.playing = 0; }
    else if (c->op == C_RESET) { E.base = 0; E.playing = 0; }
    else if (c->op == C_CANCEL) {
        if (E.rec >= 0) { struct layer *l = &E.l[E.rec]; l->on = 0; l->state = EMPTY; E.rec = -1; E.armed = 0;
            if (!any_ready()) { E.playing = 0; E.base = 0; } }
    } else if (c->op == C_CAL) { memset(E.cal, 0, CALN * sizeof(float)); E.calstart = n; E.calstate = 1; E.playing = 0; }
    else if (c->op == C_REC) {
        if (E.rec < 0) {                                /* start a layer */
            struct layer *l = &E.l[c->slot];
            l->wr = 0; l->re = INT64_MAX; l->tailed = 0; l->gm = l->gp = 0; l->len = 0; l->off = 0;
            if (base == 0) {                            /* first layer sets the loop length */
                l->rs = n;
                if (c->fixed > 0) {
                    /* the count-in must be heard in full: its first click is L frames old when heard */
                    l->rs = n + c->countin + (c->countin || E.metro ? L : 0);
                    l->re = l->rs + c->fixed; l->len = c->fixed; E.base = c->fixed;
                }
                E.t0 = l->rs; E.playing = 1;
            } else {
                if (!E.playing) { E.t0 = n + L; E.playing = 1; }
                /* a shorter layer may start on any of its own repeats inside the loop (2 bars over 4) */
                int64_t q = c->fixed > 0 && c->fixed < base && base % c->fixed == 0 ? c->fixed : base;
                int64_t ph = mod(n - E.t0, q);
                if (n < E.t0) l->rs = E.t0;
                else l->rs = ph <= LATE && ph <= q / 2 ? n - ph : n - ph + q;
                if (c->fixed > 0) { l->re = l->rs + c->fixed; l->len = c->fixed; }
                l->off = l->rs - E.t0;
            }
            E.rec = c->slot; l->state = REC;
        } else {                                        /* close it */
            struct layer *l = &E.l[E.rec];
            if (l->re != INT64_MAX) return;             /* already closing by itself */
            if (base == 0) {
                if (n - l->rs < SR / 4) return;         /* double press */
                l->re = n; l->len = n - l->rs; E.base = n - l->rs;
            } else {
                int64_t d = n - l->rs, k = d / base, ph = mod(d, base);
                if (d < 0) { k = 1; }
                else if (!(k >= 1 && ph <= LATE && ph <= base / 2)) k++;
                if (k * base > MAXF) k = MAXF / base;
                l->re = l->rs + k * base; l->len = k * base;
            }
        }
    }
}

static void record(struct layer *l, int64_t end) {      /* input is known up to frame `end` (excluded) */
    int64_t stop = l->re == INT64_MAX ? end : l->re + FADE;
    if (stop > end) stop = end;
    if (l->wr < 0) l->wr = 0;
    if (l->rs + l->wr < end - HIST) l->wr = end - HIST - l->rs;
    for (int64_t f = l->rs + l->wr; f < stop && l->wr < MAXF + FADE; f++, l->wr++)
        l->buf[l->wr] = E.hist[f & (HIST - 1)];
    if (l->re == INT64_MAX && l->wr >= MAXF) {          /* buffer full: close on the last whole loop */
        int64_t b = E.base;
        if (b == 0) { E.base = b = MAXF; }
        int64_t k = MAXF / b; l->re = l->rs + k * b; l->len = k * b;
    }
    if (l->re != INT64_MAX && l->wr >= l->len + FADE) {
        for (int i = 0; i < FADE; i++) {                /* the ringing tail runs into the head: no click */
            float w = (i + 1) / (float)(FADE + 1);
            l->buf[i] = l->buf[i] * sinf(w * M_PI_2) + l->buf[l->len + i] * cosf(w * M_PI_2);
        }
        l->off = mod(l->rs - E.t0, l->len);
        l->state = READY; E.rec = -1;
    }
}

static inline float tap(struct layer *l, float *g, int64_t f, float solo) {
    /* layer sample at timeline frame f, with a 5 ms ramp on every change of gain */
    int audible = E.playing && l->on && !l->mute;
    if (l->state == REC) audible = audible && l->re != INT64_MAX && f >= l->re - E.t0;
    else if (f < 0) audible = 0;
    float t = audible ? l->vol * solo : 0; float d = t - *g;
    if (*g == 0 && t == 0) return 0;
    const float st = 1.f / 240; *g += d > st ? st : d < -st ? -st : d;
    int64_t off = l->state == REC ? l->rs - E.t0 : l->off;
    return l->buf[mod(f - off, l->len)] * *g;
}

static void on_process(void *u, struct spa_io_position *pos) {
    uint32_t N = pos->clock.duration; if (N > MAXN) N = MAXN;
    float *in = pw_filter_get_dsp_buffer(E.in, N), *in2 = pw_filter_get_dsp_buffer(E.in2, N),
          *ol = pw_filter_get_dsp_buffer(E.outl, N), *or = pw_filter_get_dsp_buffer(E.outr, N);
    int64_t n = E.n; E.rate = pos->clock.rate.denom; E.quantum = N;
    float pk = 0, pk2 = 0;
    for (uint32_t i = 0; i < N; i++) {               /* both microphones go into the loops, each keeps its own track */
        float a = in ? in[i] : 0, b = in2 ? in2[i] : 0;
        if (!isfinite(a) || fabsf(a) > 8) a = 0;
        if (!isfinite(b) || fabsf(b) > 8) b = 0;
        E.x1[i] = a; E.x2[i] = b; E.hist[(n + i) & (HIST - 1)] = a + b;
        if (fabsf(a) > pk) pk = fabsf(a);
        if (fabsf(b) > pk2) pk2 = fabsf(b);
    }
    if (pk > E.peak) E.peak = pk;
    if (pk2 > E.peak2) E.peak2 = pk2;
    if (pk >= .985f) E.clip |= 1;                    /* which microphone clips: 1, 2 */
    if (pk2 >= .985f) E.clip |= 2;
    while (E.qr != E.qw) { do_cmd(&E.q[E.qr & 31], n); E.qr++; }
    if (E.rec >= 0) record(&E.l[E.rec], n + N);
    E.armed = E.rec >= 0 && E.l[E.rec].rs > n;
    int L = E.lat; int perf = E.perfon; float lv = E.loopvol, mv = E.micvol, bl = E.beatlen;
    int act[SLOTS], na = 0;
    for (int i = 0; i < SLOTS; i++) {
        int s = E.l[i].state;
        if ((s == READY || (s == REC && E.l[i].re != INT64_MAX)) && E.l[i].len > 0) act[na++] = i;
    }
    uint64_t w = E.pw; int has = 0;
    if (perf && E.perfpause) perf = 0;                 /* paused: nothing written, the file goes on where it stopped */
    if (perf && N > PERF - (w - E.pr)) { E.perfdrop += N; perf = -1; }
    if (perf > 0) {
        if (E.perf_first < 0) { E.perf_first = n; E.perf_first_ns = pos->clock.nsec; }
        E.perf_last = n; E.perf_last_ns = pos->clock.nsec;
    }
    for (uint32_t i = 0; i < N; i++) {
        int64_t f = n + i - E.t0; float o = 0, p = 0, x = E.hist[(n + i) & (HIST - 1)];
        for (int k = 0; k < na; k++) {
            struct layer *l = &E.l[act[k]];
            o += tap(l, &l->gm, f + L, lv);
            p += tap(l, &l->gp, f, lv);
        }
        int cnt = E.rec >= 0 && f + L < 0;              /* count-in */
        if (bl > 0 && E.playing && (E.metro || (cnt && E.base > 0))) {
            int64_t g = f + L; if (g >= 0 && E.base > 0) g = mod(g, E.base);     /* on the loop: never drifts */
            int64_t b = (int64_t)floor(g / (double)bl); int64_t at = g - (int64_t)llround(b * (double)bl);
            if (at >= 0 && at < 1200) {
                int acc = mod(b, E.beats > 0 ? E.beats : 4) == 0;
                o += .35f * sinf(at * (acc ? 1760.f : 1175.f) * 2 * (float)M_PI / SR) * expf(-at / 260.f);
            }
        }
        float mt = E.monitor ? mv : 0; E.gmon += (mt - E.gmon) * .004f;
        o += x * E.gmon;
        if (E.calstate == 1) {
            int64_t c = n + i - E.calstart; o = 0;
            if (c < CALN) { E.cal[c] = x; int64_t q = c / CALSTEP, r = c % CALSTEP;
                if (q < CALCLICKS && r < CHIRP) o = E.chirp[r]; }
            else E.calstate = 2;
        }
        o = clampf(o); if (ol) ol[i] = o; if (or) or[i] = o;
        if (perf > 0) {
            float *d = &E.perf[((w + i) & (PERF - 1)) * CH];
            d[0] = E.x1[i] * mv; d[1] = E.x2[i] * mv; d[2] = p;
            has |= (fabsf(d[0]) > 1e-5f) | (fabsf(d[1]) > 1e-5f) << 1 | (fabsf(p) > 1e-5f) << 2;
        }
    }
    if (perf > 0) { E.pw = w + N; if (has & ~E.perfhas) E.perfhas |= has; }
    E.clk_n2 = -1; E.clk_ns = pos->clock.nsec; E.clk_n = n; E.clk_n2 = n;
    E.n = n + N; E.pub_n = E.n; E.pub_t0 = E.t0;
}

static void *writer(void *u) {
    static float tmp[8192 + CH];
    for (;;) {
        int go = E.perfon; uint64_t r = E.pr, w = E.pw;
        while (r < w) { size_t k = 0;
            while (r < w && k < 8192) { memcpy(&tmp[k], &E.perf[(r++ & (PERF - 1)) * CH], CH * 4); k += CH; }
            fwrite(tmp, 4, k, E.pf); E.pr = r; }
        if (!go) break;
        usleep(20000);
    }
    return NULL;
}

static const struct pw_filter_events ev = { PW_VERSION_FILTER_EVENTS, .process = on_process };

int el_start(const char *name) {
    pw_init(NULL, NULL);
    E.rec = -1; E.loopvol = E.micvol = 1; E.lat = 1200; E.beats = 4;
    E.cal = calloc(CALN, 4);
    for (int i = 0; i < CHIRP; i++) {                   /* 1 to 6 kHz sweep: survives codecs and small drivers */
        double t = i / (double)SR, T = CHIRP / (double)SR;
        E.chirp[i] = .7f * sin(2 * M_PI * (1000 * t + 2500 / T * t * t)) * sin(M_PI * i / CHIRP);
    }
    E.loop = pw_thread_loop_new("looper", NULL);
    struct pw_properties *pr = pw_properties_new(
        PW_KEY_MEDIA_TYPE, "Audio", PW_KEY_MEDIA_CATEGORY, "Duplex", PW_KEY_MEDIA_ROLE, "DSP",
        PW_KEY_NODE_NAME, name, PW_KEY_NODE_DESCRIPTION, "Guitar Looper", PW_KEY_NODE_AUTOCONNECT, "false",
        PW_KEY_NODE_ALWAYS_PROCESS, "true", "node.force-quantum", "256", "node.lock-quantum", "true", NULL);
    E.filter = pw_filter_new_simple(pw_thread_loop_get_loop(E.loop), "Guitar Looper", pr, &ev, NULL);
    if (!E.filter) return -1;
#define PORT(d, nm) pw_filter_add_port(E.filter, d, PW_FILTER_PORT_FLAG_MAP_BUFFERS, 8, pw_properties_new( \
        PW_KEY_FORMAT_DSP, "32 bit float mono audio", PW_KEY_PORT_NAME, nm, NULL), NULL, 0)
    E.in = PORT(PW_DIRECTION_INPUT, "in"); E.in2 = PORT(PW_DIRECTION_INPUT, "in2"); E.outl = PORT(PW_DIRECTION_OUTPUT, "out_FL");
    E.outr = PORT(PW_DIRECTION_OUTPUT, "out_FR");
    if (pw_filter_connect(E.filter, PW_FILTER_FLAG_RT_PROCESS, NULL, 0) < 0) return -2;
    return pw_thread_loop_start(E.loop);
}
void el_quit(void) { pw_thread_loop_stop(E.loop); pw_filter_destroy(E.filter); pw_thread_loop_destroy(E.loop); }

static int push(int op, int slot, int64_t fixed, int64_t countin) {
    if (E.qw - E.qr >= 32) return -1;
    E.q[E.qw & 31] = (struct cmd){ op, slot, fixed, countin }; E.qw++; return 0;
}
static int take(size_t frames) {
    for (int i = 0; i < SLOTS; i++) if (E.l[i].state == EMPTY && !E.l[i].buf) {
        float *b = malloc(frames * 4); if (!b) return -1;
        memset(b, 0, frames * 4);                       /* touch the pages here, not in the audio thread */
        E.l[i].buf = b; E.l[i].on = 1; E.l[i].mute = 0; E.l[i].vol = 1; return i;
    }
    return -1;
}
/* fixed: length in frames; 0 = until the next press. Returns the slot, or -1. */
int el_rec(int64_t fixed, int64_t countin) {
    int s = -1;
    if (E.rec < 0) { s = take(MAXF + FADE); if (s < 0) return -1; }
    push(C_REC, s, fixed, countin); return s;
}
void el_play(void) { push(C_PLAY, 0, 0, 0); }
void el_stop(void) { push(C_STOP, 0, 0, 0); }
void el_cancel(void) { push(C_CANCEL, 0, 0, 0); }
void el_reset(void) { push(C_RESET, 0, 0, 0); }
void el_set_on(int s, int v) { E.l[s].on = v; }
void el_set_mute(int s, int v) { E.l[s].mute = v; }
void el_set_vol(int s, float v) { E.l[s].vol = v; }
int el_state(int s) { return E.l[s].state; }
int64_t el_len(int s) { return E.l[s].len; }
int64_t el_off(int s) { return E.l[s].off; }
int64_t el_rs(int s) { return E.l[s].rs; }                 /* input frame of the layer's first sample */
/* system time (ns) of input frame f, read on the audio clock: a layer's picture is cut on it */
int64_t el_frame_ns(int64_t f) {
    for (int k = 0; k < 100; k++) {
        int64_t a = E.clk_n2, ns = E.clk_ns, b = E.clk_n, c = E.clk_n2;
        if (a >= 0 && a == b && b == c && E.rate > 0) return ns + (f - b) * 1000000000LL / E.rate;
        usleep(200);
    }
    return 0;
}
int64_t el_written(int s) { return E.l[s].wr; }
float *el_buf(int s) { return E.l[s].buf; }
/* a finished layer gives back the 4 minutes it was given to record */
int el_shrink(int s) {
    struct layer *l = &E.l[s]; int64_t n = l->len;
    if (l->state != READY || n <= 0 || n >= MAXF) return -1;
    float *b = malloc((n + FADE) * 4), *old = l->buf; if (!b) return -1;
    memcpy(b, old, n * 4); memset(b + n, 0, FADE * 4);
    l->buf = b; usleep(60000); free(old); return 0;
}
void el_free(int s) {                                   /* let the audio thread leave the buffer first */
    if (E.rec == s) return;
    E.l[s].on = 0; E.l[s].state = EMPTY; usleep(60000); free(E.l[s].buf); E.l[s].buf = NULL; E.l[s].len = 0;
}
int el_load(const float *d, int64_t len, int64_t off, int64_t base) {
    int s = take(len + FADE); if (s < 0) return -1;
    memcpy(E.l[s].buf, d, len * 4); E.l[s].len = len; E.l[s].off = off; E.l[s].gm = E.l[s].gp = 0;
    E.base = base; E.l[s].state = READY; return s;
}
void el_set(int lat, float loopvol, float micvol, int monitor, int metro, int beats, float beatlen) {
    E.lat = lat; E.loopvol = loopvol; E.micvol = micvol; E.monitor = monitor; E.metro = metro; E.beats = beats; E.beatlen = beatlen;
}
int64_t el_base(void) { return E.base; }
int el_playing(void) { return E.playing; }
int el_recording(void) { return E.rec; }
int el_armed(void) { return E.armed; }
int el_rate(void) { return E.rate; }
int64_t el_now(void) { return E.pub_n; }
int64_t el_timeline(void) { return E.pub_n - E.pub_t0; }
float el_peak(void) { return atomic_exchange(&E.peak, 0.f); }
float el_peak2(void) { return atomic_exchange(&E.peak2, 0.f); }
int el_clip(void) { return atomic_exchange(&E.clip, 0); }
int el_closing(void) { int r = E.rec; return r >= 0 && E.l[r].re != INT64_MAX; }

int el_perf_start(const char *path) {
    E.pf = fopen(path, "wb"); if (!E.pf) return -1;
    E.pr = E.pw = 0; E.perf_first = -1; E.perfdrop = 0; E.perfhas = 0; E.perfpause = 0; E.perfon = 1;
    return pthread_create(&E.pth, NULL, writer, NULL);
}
/* raw float file, CH interleaved channels; out: first ns, last ns, frames between them, dropped frames, channels with sound */
void el_perf_stop(int64_t *o) {
    E.perfon = 0; usleep(60000); pthread_join(E.pth, NULL); fclose(E.pf);
    o[0] = E.perf_first < 0 ? 0 : E.perf_first_ns; o[1] = E.perf_last_ns; o[2] = E.perf_last - E.perf_first; o[3] = E.perfdrop;
    o[4] = E.perfhas;
}
int64_t el_perf_begin(void) { return E.perf_first < 0 ? 0 : E.perf_first_ns; }
void el_perf_pause(int on) { E.perfpause = on; }
void el_cal(void) { push(C_CAL, 0, 0, 0); }
int el_cal_state(void) { return E.calstate; }
float *el_cal_data(void) { return E.cal; }
float *el_chirp(void) { return E.chirp; }
