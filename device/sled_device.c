/* Copyright (c) 2025-2026 BlackShield LDA
 * SPDX-License-Identifier: Apache-2.0 */
/*
 * sled_device: a small but complete ShieldNet LED device for POSIX, with a
 * text "display" instead of LEDs. The program of the "Build a device" tutorial
 * on oss.shieldled.com, built on libshieldnet 1.1.0. Its structure follows
 * libshieldnet's examples/led_device.c, and it uses that example's helpers
 * (examples/example_util.h) for parsing, the key file and the address table.
 *
 *   SHIELDNET_PSK_FILE=psk.hex sled_device provision <device-id-hex-16> <store>
 *   sled_device run [-same-host] <ipv4> <port> <store>
 *
 * Three threads share the work:
 *   main thread   receives datagrams and hands them to the transport, and
 *                 prints a status line now and then;
 *   agent thread  reads whole messages from the session and lets the command
 *                 core answer them through our ops table;
 *   tick thread   started by sn_device_start_tick, drives the transport's timers.
 */
#include "shieldnet/sn_agent_dispatch.h" /* sn_agent_*: the device's message loop */
#include "shieldnet/sn_demux.h"          /* sn_classify: which handler a datagram goes to */
#include "shieldnet/sn_device.h"         /* sn_device_*, sn_handle_*: admission + session */
#include "shieldnet/sn_kdf.h"            /* sn_provision_kdev: PSK -> k_dev */
#include "shieldnet_device.h"            /* shieldnet_device_ops_t: the command core's seam */
#include "shieldnet_os.h"                /* shieldnet_os_now_ms*: the library's clock */
#include "example_util.h"                /* from libshieldnet's examples/ */

#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <sys/socket.h>

#define STRIPS       2
#define LEDS         30
#define ENVELOPE     4096                /* the largest message we accept */
#define NET_BUF      (ENVELOPE + 64)
#define MODE_PIXEL   1
#define MODE_PATTERN 2                   /* our own: the device shows its own pattern */
#define SERVICE      "_sled_l1._udp"
_Static_assert(28 + 16 + STRIPS * LEDS * 4 <= ENVELOPE, "a full frame must fit the envelope");

/* --8<-- [start:state] */
/* The "hardware" and the state STATUS reports. The ops run on the agent
 * thread; the main thread reads the same state for its status line. So every
 * op locks inside itself, around exactly what it touches (shieldnet_device.h:
 * the core never locks). */
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static struct {
    uint8_t  rgb[STRIPS * LEDS][3];
    uint8_t  brightness, fps, mode;
    bool     output_enabled;
    uint64_t frames, commands, dropped;
} fb = { .brightness = 255, .fps = 30, .mode = MODE_PATTERN, .output_enabled = true };
/* --8<-- [end:state] */

static int g_fd;                       /* the UDP socket */
static sn_device g_dev;                /* transport state: admission + the one session */
static sn_agent g_agent;               /* app layer, bound to the current session */
static atomic_int g_want_bind;         /* set by main when a new session is promoted */
static atomic_int g_bound;             /* the agent is serving a session */
static atomic_int g_stop;              /* SIGINT / SIGTERM */
static uint8_t g_raw[NET_BUF], g_dec[NET_BUF], g_decomp[NET_BUF], g_enc[NET_BUF];
static uint8_t g_scratch[SLED_DEVICE_INFO_MAX_BYTES];

/* ---- shieldnet_device_ops_t: what the command core calls ---------------- */

/* --8<-- [start:ops] */
static void op_get_geometry(void *ctx, shieldnet_device_geometry_t *out) {
    (void)ctx;
    out->num_strips = STRIPS;
    out->leds_per_strip = LEDS;
    out->led_bpp = 3;                  /* RGB; frames still arrive at 4 bytes a pixel */
    out->max_payload = ENVELOPE;
}
static void op_set_brightness(void *ctx, uint8_t v) {
    (void)ctx;
    pthread_mutex_lock(&g_lock);
    fb.brightness = v;
    pthread_mutex_unlock(&g_lock);
    printf("brightness %u\n", (unsigned)v);
}
static void op_set_fps(void *ctx, uint8_t v) {
    (void)ctx;
    pthread_mutex_lock(&g_lock);
    fb.fps = v;
    pthread_mutex_unlock(&g_lock);
}
/* The core passes only modes we have: PIXEL, and MODE_PATTERN (ext_has_mode). */
static int op_set_mode(void *ctx, uint8_t m) {
    (void)ctx;
    pthread_mutex_lock(&g_lock);
    fb.mode = m;
    pthread_mutex_unlock(&g_lock);
    printf("mode %u\n", (unsigned)m);
    return 0;
}
static int op_set_output(void *ctx, bool on) {
    (void)ctx;
    pthread_mutex_lock(&g_lock);
    fb.output_enabled = on;
    pthread_mutex_unlock(&g_lock);
    return 0;
}
static void op_note_dropped(void *ctx) {
    (void)ctx;
    pthread_mutex_lock(&g_lock);
    fb.dropped++;
    pthread_mutex_unlock(&g_lock);
}
static void op_note_command(void *ctx) {   /* every message but PIXEL_FRAME */
    (void)ctx;
    pthread_mutex_lock(&g_lock);
    fb.commands++;
    pthread_mutex_unlock(&g_lock);
}
/* --8<-- [end:ops] */

/* One LED as it would light, as a letter: R, Y, G, C, B, M or W for its
 * colour (lower case when dim), a space when dark. Brightness scales it. */
static char colour_letter(const uint8_t p[3], unsigned brightness) {
    static const char names[] = " RGYBMCW";      /* indexed by bits: 1 red, 2 green, 4 blue */
    unsigned max = p[0] > p[1] ? p[0] : p[1];
    if (p[2] > max) max = p[2];
    unsigned lit = max * brightness / 255u;
    if (lit < 16) return ' ';
    unsigned bits = (p[0] * 2u >= max) | (p[1] * 2u >= max) << 1 | (p[2] * 2u >= max) << 2;
    char c = names[bits];
    return lit < 128 ? (char)(c - 'A' + 'a') : c;
}

/* --8<-- [start:publish] */
/* PIXEL_FRAME, already validated by the core: num_pixels pixels of R, G, B, W.
 * We do not advertise `pts`, so both times are 0 and the frame is shown on
 * arrival. Outside PIXEL mode the output is not the controller's: return false
 * and the core counts the frame as dropped (note_frame_dropped). */
static bool op_publish(void *ctx, const uint8_t *px, int num_pixels,
                       int64_t frame_number, int64_t not_before_ns, int64_t not_after_ns) {
    (void)ctx; (void)not_before_ns; (void)not_after_ns;
    char line[LEDS + 1];
    unsigned sum[3] = { 0, 0, 0 };

    pthread_mutex_lock(&g_lock);
    if (fb.mode != MODE_PIXEL) { pthread_mutex_unlock(&g_lock); return false; }
    for (int i = 0; i < num_pixels; i++) {
        memcpy(fb.rgb[i], &px[4 * i], 3);           /* an RGB strip drops W */
        for (int c = 0; c < 3; c++) sum[c] += px[4 * i + c];
    }
    for (int i = 0; i < LEDS; i++) {                /* strip 0 as text */
        const uint8_t *p = fb.rgb[i];
        line[i] = i < num_pixels ? colour_letter(p, fb.brightness) : ' ';
    }
    fb.frames++;
    pthread_mutex_unlock(&g_lock);

    line[LEDS] = '\0';
    printf("frame %lld: %d px, first #%02x%02x%02x, mean #%02x%02x%02x |%s|\n",
           (long long)frame_number, num_pixels, px[0], px[1], px[2],
           sum[0] / (unsigned)num_pixels, sum[1] / (unsigned)num_pixels,
           sum[2] / (unsigned)num_pixels, line);
    return true;
}
/* --8<-- [end:publish] */

/* --8<-- [start:status] */
static void op_get_status(void *ctx, shieldnet_device_status_t *out) {
    (void)ctx;
    memset(out, 0, sizeof *out);
    pthread_mutex_lock(&g_lock);
    out->frame_count = fb.frames;
    out->command_count = fb.commands;
    out->pixel_frames_dropped = fb.dropped;
    out->mode = fb.mode;
    out->output_enabled = fb.output_enabled;
    out->brightness = fb.brightness;
    out->target_fps = fb.fps;
    pthread_mutex_unlock(&g_lock);
    out->connected = atomic_load(&g_bound) != 0;
}

static void op_get_tx_scratch(void *ctx, uint8_t **buf, size_t *cap) {
    (void)ctx;
    *buf = g_scratch;                  /* DEVICE_INFO is built here; the core never allocates */
    *cap = sizeof g_scratch;
}
static void op_emit_event(void *ctx, shieldnet_device_event_t ev, uint8_t arg) {
    (void)ctx; (void)arg;
    fprintf(stderr, "event: %s\n", ev == SHIELDNET_EVT_FRAME_ERROR ? "malformed frame"
                                                                  : "unknown command");
}
/* Every response goes out sealed through the agent, on the agent's thread. */
static int op_send_response(void *ctx, uint8_t kind, const uint8_t *body, size_t len) {
    (void)ctx;
    return sn_agent_respond(&g_agent, shieldnet_os_now_ms(), kind, body, len);
}
/* --8<-- [end:status] */

/* --8<-- [start:ext] */
/* A mode of our own needs an extension: one capability that names it (x- for a
 * private one, sled 7.7) and has_mode. handle is required; we add no commands. */
static bool ext_has_mode(void *ctx, uint8_t mode) { (void)ctx; return mode == MODE_PATTERN; }
static int ext_handle(void *ctx, const shieldnet_device_ops_t *dev, uint8_t kind,
                      uint64_t msgnum, const uint8_t *payload, size_t len) {
    (void)ctx; (void)dev; (void)kind; (void)msgnum; (void)payload; (void)len;
    return SHIELDNET_EXT_UNHANDLED;    /* the core answers ERR_UNKNOWN_KIND */
}
static const char *const g_ext_caps[] = { "x-pattern" };
static const shieldnet_device_ext_t g_ext = {
    .caps = g_ext_caps, .cap_count = 1, .handle = ext_handle, .has_mode = ext_has_mode,
};

static const shieldnet_device_ops_t g_ops = {
    .get_geometry = op_get_geometry,       .set_brightness = op_set_brightness,
    .set_fps = op_set_fps,                 .set_mode = op_set_mode,
    .set_output_enabled = op_set_output,   .publish_pixel_frame_at = op_publish,
    .note_frame_dropped = op_note_dropped, .note_command = op_note_command,
    .get_status = op_get_status,           .get_tx_scratch = op_get_tx_scratch,
    .emit_event = op_emit_event,           .send_response = op_send_response,
    .ext = &g_ext,
};
/* --8<-- [end:ext] */

/* ---- the agent thread (sn_agent_dispatch.h) ----------------------------- */

/* --8<-- [start:agent] */
static void *agent_main(void *arg) {
    (void)arg;
    while (!atomic_load(&g_stop)) {
        /* Bind to each newly promoted session, here and only here, so binding and
         * stepping stay on one thread. If the agent already serves the current
         * session (an earlier bind took it), neither end nor bind. */
        if (atomic_exchange(&g_want_bind, 0) &&
            !sn_device_session_active(&g_dev, g_agent.io_st.gen)) {
            if (atomic_load(&g_bound)) sn_agent_end(&g_agent);
            int ok = sn_agent_init(&g_agent, &g_dev, &g_ops, g_raw, sizeof g_raw, g_dec,
                                   sizeof g_dec, g_decomp, sizeof g_decomp, g_enc,
                                   sizeof g_enc) == 0;
            atomic_store(&g_bound, ok);
            if (ok) printf("session started\n");
        }
        if (!atomic_load(&g_bound)) { shieldnet_os_sleep_ms(5); continue; }
        /* Read one message and dispatch it to the ops (waits up to 100 ms). */
        int r = sn_agent_step(&g_agent, shieldnet_os_now_ms(), 100);
        if (r < 0 && r != SN_AGENT_REFUSED) {   /* the stream is lost: end the session */
            sn_agent_end(&g_agent);
            atomic_store(&g_bound, 0);
            printf("session ended\n");
        }
    }
    if (atomic_load(&g_bound)) sn_agent_end(&g_agent);
    return NULL;
}
/* --8<-- [end:agent] */

/* The session's output sink: send to the address the session was admitted from. */
static void send_to(void *ctx, const uint8_t *buf, size_t len, const uint8_t dst[18]) {
    (void)ctx;
    struct sockaddr_in to = { .sin_family = AF_INET };
    memcpy(&to.sin_addr.s_addr, dst + 12, 4);
    to.sin_port = htons((uint16_t)((dst[16] << 8) | dst[17]));
    if (sendto(g_fd, buf, len, 0, (struct sockaddr *)&to, sizeof to) < 0) perror("sendto");
}

static void on_signal(int sig) { (void)sig; atomic_store(&g_stop, 1); }

/* --8<-- [start:provision] */
/* The store: device_id (8 bytes) then k_dev (32), mode 600. Never the PSK. */
static int provision(const char *id_hex, const char *path) {
    uint8_t rec[40], psk[32];
    if (ex_unhex(id_hex, rec, 8) != 0) { fprintf(stderr, "bad device id\n"); return 2; }
    if (ex_load_psk(psk) != 0) return 2;
    /* Derives k_dev and wipes psk, whatever it returns. */
    if (sn_provision_kdev(psk, rec, rec + 8) != 0) { fprintf(stderr, "k_dev\n"); return 1; }
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    int ok = fd >= 0 && write(fd, rec, sizeof rec) == (ssize_t)sizeof rec;
    if (fd >= 0 && close(fd) != 0) ok = 0;
    sodium_memzero(rec, sizeof rec);
    if (!ok) { perror(path); return 1; }
    printf("provisioned %s: device_id %s and k_dev stored, PSK not kept\n", path, id_hex);
    return 0;
}

static int load_store(const char *path, uint8_t device_id[8], uint8_t k_dev[32]) {
    uint8_t rec[41];
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) { perror(path); return -1; }
    ssize_t n = read(fd, rec, sizeof rec);
    close(fd);
    if (n == 40) { memcpy(device_id, rec, 8); memcpy(k_dev, rec + 8, 32); }
    sodium_memzero(rec, sizeof rec);
    if (n != 40) { fprintf(stderr, "%s: not a device store\n", path); return -1; }
    return 0;
}
/* --8<-- [end:provision] */

/* --8<-- [start:instance] */
/* The mDNS instance name: a canonical UUID whose last six bytes are the first
 * six of device_id (sled 8), so a controller can read the device_id from
 * discovery. The other ten bytes are a hash of them with the UUID version 8
 * and variant bits set: stable across restarts. (The reference board does the
 * same with its own hash context.) */
static int instance_name(const uint8_t device_id[8], char out[37]) {
    static const char ctx[] = "sled-tutorial/mdns-instance";
    uint8_t h[crypto_hash_sha256_BYTES], u[16];
    if (device_id[6] != 0 || device_id[7] != 0) return -1;   /* discovery cannot carry it */
    crypto_hash_sha256_state st;
    crypto_hash_sha256_init(&st);
    crypto_hash_sha256_update(&st, (const uint8_t *)ctx, sizeof ctx - 1);
    crypto_hash_sha256_update(&st, device_id, 6);
    crypto_hash_sha256_final(&st, h);
    memcpy(u, h, 10);
    memcpy(u + 10, device_id, 6);
    u[6] = (u[6] & 0x0f) | 0x80;
    u[8] = (u[8] & 0x3f) | 0x80;
    snprintf(out, 37, "%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x",
             u[0], u[1], u[2], u[3], u[4], u[5], u[6], u[7], u[8], u[9], u[10], u[11], u[12],
             u[13], u[14], u[15]);
    return 0;
}
/* --8<-- [end:instance] */

static int run(int same_host, const char *ip, const char *port_s, const char *store) {
    struct sockaddr_in addr = { .sin_family = AF_INET };
    uint8_t device_id[8], k_dev[32];
    uint16_t port;
    if (inet_pton(AF_INET, ip, &addr.sin_addr) != 1 || ex_parse_port(port_s, 0, &port) != 0) {
        fprintf(stderr, "bad address or port\n");
        return 2;
    }
    addr.sin_port = htons(port);

    /* --8<-- [start:init] */
    if (load_store(store, device_id, k_dev) != 0) return 1;

    /* Start-up secrets from the CSPRNG, fresh at every start, never stored
     * (transport 3.4, 3.5). The epoch's top 8 bits must be clear. */
    uint8_t cookie_secret[32], epoch[8];
    randombytes_buf(cookie_secret, sizeof cookie_secret);
    do { randombytes_buf(epoch, sizeof epoch); epoch[0] = 0; } while (sodium_is_zero(epoch, 8));

    /* This host's addresses, for transport 7.2's own-address and broadcast
     * checks. The table must outlive the device; an empty one skips the checks. */
    size_t n_local = 0;
    sn_prefix *local = ex_local_prefixes(&n_local);
    if (local == NULL) { fprintf(stderr, "no local IPv4 prefixes\n"); return 1; }

    int rc = sn_device_init_kdev(&g_dev, k_dev, device_id, cookie_secret, epoch, local,
                                 n_local, shieldnet_os_now_ms64());
    sodium_memzero(k_dev, sizeof k_dev);             /* the device keeps its own copy */
    sodium_memzero(cookie_secret, sizeof cookie_secret);
    if (rc != 0) { fprintf(stderr, "sn_device_init_kdev failed\n"); return 1; }
    if (sn_device_locks_init(&g_dev) != 0) { fprintf(stderr, "sn_device_locks_init failed\n"); return 1; }
    /* DEVELOPMENT ONLY: transport 7.2 drops datagrams from this host's own
     * addresses, so a client on the same machine is never admitted. */
    if (same_host) {
        sn_device_set_source_check(&g_dev, 0);
        fprintf(stderr, "warning: -same-host: source checks are OFF (development only)\n");
    }
    sn_device_set_send_to(&g_dev, send_to, NULL);
    /* --8<-- [end:init] */

    /* One socket, bound to one address (not 0.0.0.0); a 200 ms receive timeout
     * lets the loop notice a stop request. */
    struct timeval tv = { 0, 200000 };
    socklen_t alen = sizeof addr;
    g_fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (g_fd < 0 || setsockopt(g_fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv) != 0 ||
        ex_ignore_path_mtu(g_fd) != 0 ||
        bind(g_fd, (struct sockaddr *)&addr, sizeof addr) != 0 ||
        getsockname(g_fd, (struct sockaddr *)&addr, &alen) != 0) {
        perror("socket");
        return 1;
    }

    /* What to advertise over mDNS (sled 8); this program does not announce itself. */
    char instance[37], caps[128];
    shieldnet_device_geometry_t geo;
    op_get_geometry(NULL, &geo);
    if (instance_name(device_id, instance) != 0 ||
        !shieldnet_device_caps_str(&g_ops, &geo, caps, sizeof caps)) {
        fprintf(stderr, "device_id must end in 0000 to be discoverable\n");
        return 1;
    }
    printf("listening on %s:%u\n", ip, ntohs(addr.sin_port));
    printf("advertise: %s.%s port %u txt type=LedMatrix caps=%s\n", instance, SERVICE,
           ntohs(addr.sin_port), caps);

    struct sigaction sa = { .sa_handler = on_signal };
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    pthread_t agent;
    if (sn_device_start_tick(&g_dev, 15) != 0 ||                  /* transport timers */
        pthread_create(&agent, NULL, agent_main, NULL) != 0) {
        fprintf(stderr, "cannot start threads\n");
        return 1;
    }

    /* --8<-- [start:receive] */
    uint64_t last_print = 0, printed_frames = 0;
    while (!atomic_load(&g_stop)) {
        uint8_t buf[2048], a16[16];
        struct sockaddr_in from;
        socklen_t flen = sizeof from;
        ssize_t n = recvfrom(g_fd, buf, sizeof buf, 0, (struct sockaddr *)&from, &flen);
        uint64_t now = shieldnet_os_now_ms64();
        if (n > 0 && from.sin_family == AF_INET) {
            ex_a16(&from.sin_addr, a16);
            uint16_t sport = ntohs(from.sin_port);
            /* sn_classify drops what transport 7.2 rejects; -same-host skips that. */
            sn_class cls = same_host ? sn_classify_datagram(SN_ROLE_DEVICE, buf, (size_t)n)
                                     : sn_classify(SN_ROLE_DEVICE, 1, a16, local, n_local,
                                                   buf, (size_t)n);
            if (cls == SN_CLASS_INIT) {           /* INIT -> RETRY, stateless */
                uint8_t out[SN_RETRY_LEN];
                if (sn_handle_init(&g_dev, buf, (size_t)n, a16, sport, now, out) == SN_RETRY_LEN)
                    sendto(g_fd, out, sizeof out, 0, (struct sockaddr *)&from, flen);
            } else if (cls == SN_CLASS_FINISH) {  /* FINISH -> ADMIT */
                uint8_t out[SN_ADMIT_LEN];
                if (sn_handle_finish(&g_dev, buf, (size_t)n, a16, sport, now, out) == SN_ADMIT_LEN)
                    sendto(g_fd, out, sizeof out, 0, (struct sockaddr *)&from, flen);
            } else if (cls == SN_CLASS_ENVELOPE) {
                /* Session traffic. PROMOTED: a client just took control. */
                if (sn_handle_envelope(&g_dev, buf, (size_t)n, a16, sport, now) == SN_ENV_PROMOTED)
                    atomic_store(&g_want_bind, 1);
            }
        }
        /* --8<-- [end:receive] */
        /* A status line every 5 s while frames arrive: the main thread reads the
         * state the ops write, under the same lock. */
        if (now - last_print >= 5000) {
            pthread_mutex_lock(&g_lock);
            uint64_t frames = fb.frames, dropped = fb.dropped;
            unsigned mode = fb.mode, brightness = fb.brightness;
            pthread_mutex_unlock(&g_lock);
            if (frames != printed_frames)
                printf("status: %llu frames, %llu dropped, mode %u, brightness %u\n",
                       (unsigned long long)frames, (unsigned long long)dropped, mode, brightness);
            printed_frames = frames;
            last_print = now;
        }
    }

    /* --8<-- [start:teardown] */
    /* Teardown, in this order: timers, the session (which wakes a waiting
     * agent), the agent thread, then every key the device holds. */
    printf("stopping\n");
    sn_device_stop_tick();
    sn_device_end_primary(&g_dev, sn_device_current_gen(&g_dev));
    pthread_join(agent, NULL);
    sn_device_release_primary(&g_dev);
    sn_device_wipe(&g_dev);
    sn_device_locks_free(&g_dev);
    close(g_fd);
    free(local);
    return 0;
    /* --8<-- [end:teardown] */
}

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc == 4 && strcmp(argv[1], "provision") == 0) return provision(argv[2], argv[3]);
    if (argc >= 2 && strcmp(argv[1], "run") == 0) {
        int same_host = argc == 6 && strcmp(argv[2], "-same-host") == 0;
        if (argc == 5 + same_host)
            return run(same_host, argv[2 + same_host], argv[3 + same_host], argv[4 + same_host]);
    }
    fprintf(stderr, "usage: SHIELDNET_PSK_FILE=<file> %s provision <device-id-hex-16> <store>\n"
                    "       %s run [-same-host] <ipv4> <port> <store>\n", argv[0], argv[0]);
    return 2;
}
