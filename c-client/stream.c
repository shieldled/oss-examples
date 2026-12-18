/* Copyright (c) 2025-2026 BlackShield LDA
 * SPDX-License-Identifier: Apache-2.0 */
/*
 * stream: find a ShieldLED device, stream a moving rainbow to it, and put it
 * back on exit. The program of the "Write a client in C" tutorial on
 * oss.shieldled.com, built on libshieldnet-client 1.0.2.
 *
 *   stream --psk-file FILE [--discover] [--instance UUID] [--address IPV4 [--port N]]
 *          [--service TYPE]... [--same-host] [--fps N] [--brightness N] [--seconds N]
 */
#define _POSIX_C_SOURCE 200809L
#include <shieldnet_client.h>

#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define PIXEL        1      /* the PIXEL mode: pixel frames drive the LEDs */
#define DEFAULT_PORT 7700   /* the reference board's ShieldNet port */
#define MAX_FOUND    32

struct options {
    const char *psk_file, *instance, *address;
    unsigned port, fps, brightness, seconds;
    int discover, same_host;
    const char *services[SNC_DISCOVER_SERVICES_MAX];   /* --service, or every ShieldLED type */
    size_t n_services;
};

/* Ctrl-C, kill and the --seconds alarm all just set this. */
static volatile sig_atomic_t stop;
static void on_signal(int sig) { (void)sig; stop = 1; }

static void sleep_ms(long ms)
{
    struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };
    nanosleep(&ts, NULL);
}

static double now_s(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + (double)t.tv_nsec / 1e9;
}

/* --8<-- [start:discover] */
struct found_list {
    snc_found dev[MAX_FOUND];
    int n;
};

/* Runs on the library's I/O thread: keep it short and never block. A device heard
 * on two interfaces is reported twice; keep the first. */
static void on_found(void *ud, const snc_found *f)
{
    struct found_list *l = ud;
    for (int i = 0; i < l->n; i++)
        if (strcmp(l->dev[i].instance, f->instance) == 0 && strcmp(l->dev[i].addr, f->addr) == 0
            && l->dev[i].port == f->port)
            return;
    if (l->n < MAX_FOUND) l->dev[l->n++] = *f;
}

/* Names and labels come from the network unchecked: print only plain characters. */
static const char *printable(char *out, size_t cap, const char *s)
{
    size_t n = 0;
    for (; *s && n + 1 < cap; s++) out[n++] = (*s >= 0x20 && *s <= 0x7e) ? *s : '?';
    out[n] = '\0';
    return out;
}

static void print_found(const snc_found *f, const char *indent)
{
    char label[64], inst[64];
    printf("%s%s  %s:%u  %s\n", indent, f->label[0] ? printable(label, sizeof label, f->label) : "?",
           f->addr, (unsigned)f->port, printable(inst, sizeof inst, f->instance));
}

/* Browse mDNS for 3 seconds. */
static int discover(snc_ctx *ctx, const struct options *o, struct found_list *l)
{
    l->n = 0;
    int rc = o->n_services > 0
        ? snc_discover_services(ctx, o->services, o->n_services, 3000, on_found, l)
        : snc_discover(ctx, 3000, on_found, l);
    if (rc != SNC_OK) fprintf(stderr, "discover: %s\n", snc_strerror(rc));
    return rc;
}

/* Where the device is: from --address, or from discovery. */
static int find_device(snc_ctx *ctx, const struct options *o, char addr[16], uint16_t *port,
                       char instance[64])
{
    if (o->address != NULL) {
        snprintf(addr, 16, "%s", o->address);
        *port = (uint16_t)o->port;
        snprintf(instance, 64, "%s", o->instance);
        return 0;
    }
    struct found_list *l = calloc(1, sizeof *l);
    if (l == NULL || discover(ctx, o, l) != SNC_OK) { free(l); return -1; }
    int pick = -1, matches = 0;
    for (int i = 0; i < l->n; i++) {
        if (o->instance == NULL || strcasecmp(l->dev[i].instance, o->instance) == 0) {
            pick = i;
            matches++;
        }
    }
    if (matches != 1) {
        for (int i = 0; i < l->n; i++)
            if (o->instance == NULL || strcasecmp(l->dev[i].instance, o->instance) == 0)
                print_found(&l->dev[i], "  ");
        fprintf(stderr, "%d devices found; pick one with --instance, "
                        "or use --address and --instance\n", matches);
        free(l);
        return -1;
    }
    const snc_found *f = &l->dev[pick];
    char label[64];
    printf("found %s at %s:%u\n", f->label[0] ? printable(label, sizeof label, f->label) : "?",
           f->addr, (unsigned)f->port);
    memcpy(addr, f->addr, 16);
    *port = f->port;
    memcpy(instance, f->instance, 64);
    free(l);
    return 0;
}
/* --8<-- [end:discover] */

/* --8<-- [start:psk] */
/* A wipe the compiler cannot remove. */
static void wipe(void *p, size_t n)
{
    volatile unsigned char *v = p;
    while (n--) *v++ = 0;
}

static int hex_digit(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

/* Read a 32-byte key written as 64 hex digits (spaces and line breaks allowed).
 * read(2), not stdio, so no FILE buffer keeps a copy; every buffer is wiped. */
static int load_psk(const char *path, uint8_t psk[32])
{
    char buf[256];
    size_t n = 0, digits = 0;
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) { perror(path); return -1; }
    struct stat sb;
    if (fstat(fd, &sb) == 0 && (sb.st_mode & 077))
        fprintf(stderr, "warning: other users can read %s; chmod 600 it\n", path);
    for (;;) {
        ssize_t r = read(fd, buf + n, sizeof buf - n);
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) break;
        n += (size_t)r;
        if (n == sizeof buf) break;
    }
    close(fd);
    int ok = n < sizeof buf;
    for (size_t i = 0; i < n && ok; i++) {
        int v = hex_digit(buf[i]);
        if (v < 0) { ok = buf[i] == ' ' || buf[i] == '\t' || buf[i] == '\r' || buf[i] == '\n'; continue; }
        if (digits == 64) { ok = 0; break; }
        if (digits % 2 == 0) psk[digits / 2] = (uint8_t)(v << 4);
        else psk[digits / 2] |= (uint8_t)v;
        digits++;
    }
    wipe(buf, sizeof buf);
    if (!ok || digits != 64) {
        wipe(psk, 32);
        fprintf(stderr, "%s: want 64 hex digits\n", path);
        return -1;
    }
    return 0;
}
/* --8<-- [end:psk] */

/* --8<-- [start:animation] */
/* A colour wheel along each output, turning once every 4 seconds. A frame is 4
 * bytes per LED, R, G, B, W, output after output, whatever the LED type. The
 * position comes from the time since the start, so dropped frames do not slow it. */
static void rainbow(uint8_t *px, unsigned outputs, unsigned leds, double t)
{
    unsigned shift = (unsigned)(t / 4.0 * leds) % leds;
    for (unsigned i = 0; i < leds; i++) {
        unsigned pos = (i + shift) % leds, seg = pos * 768u / leds / 256u;
        uint8_t x = (uint8_t)(pos * 768u / leds % 256u), r, g, b;
        if (seg == 0)      { r = 255 - x; g = x;       b = 0; }
        else if (seg == 1) { r = 0;       g = 255 - x; b = x; }
        else               { r = x;       g = 0;       b = 255 - x; }
        for (unsigned s = 0; s < outputs; s++) {
            uint8_t *p = &px[((size_t)s * leds + i) * 4];
            p[0] = r; p[1] = g; p[2] = b; p[3] = 0;   /* W stays 0: colour only */
        }
    }
}
/* --8<-- [end:animation] */

/* --8<-- [start:info] */
/* The device, the mode it was in before us, and the frame buffer. */
struct session {
    snc_device *dev;
    unsigned outputs, leds;
    uint8_t *px;
    size_t len;
    int prev_mode;          /* -1 until the first setup */
    uint8_t brightness;
};

/* Check that the device takes pixel frames and that a whole frame fits in one. */
static int read_info(struct session *s)
{
    snc_device_info info = { .struct_size = sizeof info };
    size_t max_len = 0;
    int rc = snc_get_device_info(s->dev, &info, 0);   /* cached from the handshake */
    if (rc == SNC_OK && !info.has_pixel) {
        fprintf(stderr, "the device does not take pixel frames\n");
        return SNC_ENOTSUP;
    }
    if (rc == SNC_OK) rc = snc_frame_max_len(s->dev, &max_len);
    if (rc != SNC_OK) { fprintf(stderr, "device info: %s\n", snc_strerror(rc)); return rc; }
    size_t len = (size_t)info.strips * info.leds * 4;  /* always 4 bytes per LED */
    printf("%u outputs x %u LEDs, %s, frames up to %zu bytes\n", (unsigned)info.strips,
           (unsigned)info.leds, info.bpp == 4 ? "RGBW" : "RGB", max_len);
    if (len == 0 || len > max_len) {
        fprintf(stderr, "a whole frame is %zu bytes; the device takes at most %zu\n", len, max_len);
        return SNC_ETOO_LARGE;
    }
    if (len != s->len) {
        uint8_t *px = realloc(s->px, len);
        if (px == NULL) return SNC_ENOMEM;
        s->px = px;
        s->len = len;
    }
    s->outputs = info.strips;
    s->leds = info.leds;
    return SNC_OK;
}
/* --8<-- [end:info] */

/* --8<-- [start:session] */
/* Read DEVICE_INFO, switch to PIXEL mode and set the brightness. */
static int setup(struct session *s)
{
    uint8_t mode, output_on;
    int rc = read_info(s);
    if (rc != SNC_OK) return rc;
    rc = snc_get_mode(s->dev, &mode, &output_on, 2000);
    if (rc != SNC_OK) { fprintf(stderr, "get mode: %s\n", snc_strerror(rc)); return rc; }
    if (s->prev_mode < 0) {          /* only the first time: after a */
        s->prev_mode = mode;         /* reconnect the mode is ours */
        printf("device mode %u\n", (unsigned)mode);
    }
    if (!output_on) printf("warning: the device's output is off; nothing will show\n");
    if (mode != PIXEL) {
        snc_ack ack = { .struct_size = sizeof ack };
        rc = snc_set_mode(s->dev, PIXEL, &ack, 2000);
        if (rc == SNC_EDEVICE) fprintf(stderr, "set mode: refused (status %u)\n", ack.status);
        else if (rc != SNC_OK) fprintf(stderr, "set mode: %s\n", snc_strerror(rc));
        if (rc != SNC_OK) return rc;
    }
    rc = snc_set_brightness(s->dev, s->brightness, NULL, 2000);
    if (rc != SNC_OK) fprintf(stderr, "set brightness: %s\n", snc_strerror(rc));
    return rc;
}
/* --8<-- [end:session] */

/* --8<-- [start:reconnect] */
static atomic_int session_lost;

/* Runs on the I/O thread when the session ends: just note it. */
static void on_event(void *ud, snc_device *dev, int event, int reason)
{
    (void)ud; (void)dev; (void)reason;
    if (event == SNC_EV_SESSION_DEAD) atomic_store(&session_lost, 1);
}

static int is_session_error(int rc)
{
    return rc == SNC_ESESSION_DEAD || rc == SNC_ENOT_CONNECTED || rc == SNC_EDESYNC;
}

/* Take control again after the session ended, then set everything up again. */
static int reconnect(struct session *s)
{
    double end = now_s() + 30.0;
    for (;;) {
        atomic_store(&session_lost, 0);
        int rc = snc_reconnect(s->dev, 5000);
        if (rc == SNC_OK) rc = setup(s);
        if (rc == SNC_OK) { printf("reconnected\n"); return SNC_OK; }
        if (rc != SNC_EADMISSION && rc != SNC_EIO && rc != SNC_ETIMEOUT && !is_session_error(rc))
            return rc;               /* waiting will not help */
        if (stop || now_s() > end) {
            fprintf(stderr, "reconnect: %s\n", snc_strerror(rc));
            return rc;
        }
        sleep_ms(1000);
    }
}
/* --8<-- [end:reconnect] */

/* --8<-- [start:finish] */
/* Blank the LEDs and give the device back in the mode we found it in. */
static void finish(struct session *s, uint64_t frame_no)
{
    memset(s->px, 0, s->len);
    int rc = SNC_EBUSY;
    for (int i = 0; i < 50 && rc == SNC_EBUSY; i++) {       /* the slot may hold a frame still */
        rc = snc_push_frame(s->dev, frame_no, s->px, s->len, 0, 0);
        if (rc == SNC_EBUSY) sleep_ms(10);
    }
    for (int i = 0; i < 50 && snc_frame_busy(s->dev) == 1; i++)  /* wait until it has left */
        sleep_ms(10);
    if (rc == SNC_OK) rc = snc_ping(s->dev, 1000);      /* answered: the black frame arrived */
    if (rc == SNC_OK && s->prev_mode >= 0 && s->prev_mode != PIXEL)
        rc = snc_set_mode(s->dev, (uint8_t)s->prev_mode, NULL, 2000);
    if (rc == SNC_OK) printf("sent black, device left in mode %d\n", s->prev_mode);
    else fprintf(stderr, "warning: while stopping: %s\n", snc_strerror(rc));
}
/* --8<-- [end:finish] */

/* --8<-- [start:stream] */
/* Push one frame per tick; when the device is busy, drop that frame. */
static int stream(struct session *s, unsigned fps, unsigned seconds)
{
    const long period_ns = 1000000000L / (long)fps;
    uint64_t frame_no = 0, sent = 0, busy = 0;
    double start = now_s(), last_report = start;
    struct timespec next, now;
    int rc = SNC_OK;

    clock_gettime(CLOCK_MONOTONIC, &next);
    alarm(seconds);                          /* 0: no alarm, stream until Ctrl-C */
    while (!stop) {
        /* Sleep until the next tick, on an absolute clock so the rate does not drift. */
        next.tv_nsec += period_ns;
        if (next.tv_nsec >= 1000000000L) { next.tv_sec++; next.tv_nsec -= 1000000000L; }
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
        clock_gettime(CLOCK_MONOTONIC, &now);
        if (now.tv_sec > next.tv_sec || (now.tv_sec == next.tv_sec && now.tv_nsec > next.tv_nsec))
            next = now;                      /* fell behind: skip, never catch up */
        if (stop) break;

        rc = atomic_load(&session_lost) ? SNC_ESESSION_DEAD : snc_frame_busy(s->dev);
        if (rc == 0) {                       /* the slot is free: push */
            rainbow(s->px, s->outputs, s->leds, now_s() - start);
            rc = snc_push_frame(s->dev, frame_no, s->px, s->len, 0, 0);  /* 0, 0: show now */
            if (rc == SNC_OK) { frame_no++; sent++; }
        }
        if (rc == 1 || rc == SNC_EBUSY) {
            busy++;                          /* the newest frame comes next tick */
            rc = SNC_OK;
        } else if (is_session_error(rc)) {
            printf("session lost; reconnecting\n");
            rc = reconnect(s);
        }
        if (rc != SNC_OK) {
            if (!is_session_error(rc)) fprintf(stderr, "stream: %s\n", snc_strerror(rc));
            break;
        }
        if (now_s() - last_report >= 5.0) {
            printf("%llu frames sent, %llu dropped (device busy)\n",
                   (unsigned long long)sent, (unsigned long long)busy);
            last_report = now_s();
        }
    }
    if (rc == SNC_OK || !is_session_error(rc)) finish(s, frame_no);
    printf("%llu frames sent, %llu dropped (device busy)\n",
           (unsigned long long)sent, (unsigned long long)busy);
    return rc;
}
/* --8<-- [end:stream] */

static void usage(const char *argv0)
{
    fprintf(stderr,
            "usage: %s --psk-file FILE [--discover] [--instance UUID]\n"
            "          [--address IPV4 [--port N]] [--service TYPE]... [--same-host]\n"
            "          [--fps N] [--brightness 0-255] [--seconds N]\n", argv0);
}

static int parse_uint(const char *s, unsigned lo, unsigned hi, unsigned *out)
{
    char *end;
    errno = 0;
    unsigned long v = strtoul(s, &end, 10);
    if (*s < '0' || *s > '9' || *end != '\0' || errno != 0 || v < lo || v > hi) return -1;
    *out = (unsigned)v;
    return 0;
}

static int parse_args(int argc, char **argv, struct options *o)
{
    static const struct option longopts[] = {
        { "psk-file", required_argument, NULL, 'k' }, { "discover", no_argument, NULL, 'd' },
        { "instance", required_argument, NULL, 'i' }, { "address", required_argument, NULL, 'a' },
        { "port", required_argument, NULL, 'p' },     { "same-host", no_argument, NULL, 'H' },
        { "fps", required_argument, NULL, 'f' },      { "brightness", required_argument, NULL, 'b' },
        { "seconds", required_argument, NULL, 't' },  { "service", required_argument, NULL, 's' },
        { NULL, 0, NULL, 0 },
    };
    *o = (struct options){ .port = DEFAULT_PORT, .fps = 30, .brightness = 128 };
    int c, bad = 0;
    while (!bad && (c = getopt_long(argc, argv, "", longopts, NULL)) != -1) {
        switch (c) {
        case 'k': o->psk_file = optarg; break;
        case 'd': o->discover = 1; break;
        case 'i': o->instance = optarg; break;
        case 'a': o->address = optarg; break;
        case 'p': bad = parse_uint(optarg, 1, 65535, &o->port); break;
        case 'H': o->same_host = 1; break;
        case 'f': bad = parse_uint(optarg, 1, 120, &o->fps); break;
        case 'b': bad = parse_uint(optarg, 0, 255, &o->brightness); break;
        case 't': bad = parse_uint(optarg, 1, 86400, &o->seconds); break;
        case 's': bad = o->n_services == SNC_DISCOVER_SERVICES_MAX;
                  if (!bad) o->services[o->n_services++] = optarg;
                  break;
        default: bad = 1; break;
        }
    }
    if (bad || optind != argc || o->psk_file == NULL) return -1;
    if (o->address != NULL && o->instance == NULL) {
        fprintf(stderr, "--address needs --instance: the device ID comes from it\n");
        return -1;
    }
    return 0;
}

/* --8<-- [start:main] */
int main(int argc, char **argv)
{
    struct options o;
    if (parse_args(argc, argv, &o) != 0) { usage(argv[0]); return 2; }
    setvbuf(stdout, NULL, _IOLBF, 0);
    struct sigaction sa = { .sa_handler = on_signal };
    sigaction(SIGINT, &sa, NULL);    /* Ctrl-C */
    sigaction(SIGTERM, &sa, NULL);   /* kill */
    sigaction(SIGALRM, &sa, NULL);   /* --seconds */

    snc_ctx *ctx = snc_ctx_new(NULL);    /* starts the library's I/O thread */
    if (ctx == NULL) { fprintf(stderr, "snc_ctx_new failed\n"); return 1; }
    if (o.discover) {
        struct found_list *l = calloc(1, sizeof *l);
        int rc = l != NULL ? discover(ctx, &o, l) : SNC_ENOMEM;
        for (int i = 0; rc == SNC_OK && i < l->n; i++) print_found(&l->dev[i], "");
        free(l);
        snc_ctx_free(ctx);
        return rc == SNC_OK ? 0 : 1;
    }

    char addr[16], instance[64];
    uint16_t port;
    snc_connect_opts co = { .struct_size = sizeof co };
    if (find_device(ctx, &o, addr, &port, instance) != 0) { snc_ctx_free(ctx); return 1; }
    if (snc_device_id_from_instance(instance, co.device_id) != SNC_OK) {   /* the device ID */
        fprintf(stderr, "%s is not a UUID instance name\n", instance);
        snc_ctx_free(ctx);
        return 1;
    }
    if (load_psk(o.psk_file, co.psk) != 0) { snc_ctx_free(ctx); return 1; }
    co.addr = addr;
    co.port = port;
    if (o.same_host) co.flags = SNC_CONNECT_SAME_HOST;   /* a device on this machine */

    snc_device *dev = NULL;
    int rc = snc_connect(ctx, &co, &dev);
    wipe(co.psk, sizeof co.psk);         /* connect() no longer needs it */
    if (rc != SNC_OK) {
        fprintf(stderr, "cannot connect to %s:%u: %s\n", addr, (unsigned)port, snc_strerror(rc));
        snc_ctx_free(ctx);
        return 1;
    }
    snc_set_event_cb(dev, on_event, NULL);

    struct session s = { .dev = dev, .prev_mode = -1, .brightness = (uint8_t)o.brightness };
    rc = setup(&s);
    if (rc == SNC_OK) rc = stream(&s, o.fps, o.seconds);
    free(s.px);
    snc_close(dev);
    snc_ctx_free(ctx);
    return rc == SNC_OK ? 0 : 1;
}
/* --8<-- [end:main] */
