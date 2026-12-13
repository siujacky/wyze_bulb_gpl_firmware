/* SPDX-License-Identifier: MIT */
/*
 * thingino-fusslink: lightweight on-camera fuss-cam.us registration, TLS/WSS fMP4 proxy,
 * and native Thingino motors PTZ daemon + CLI.
 *
 * Built for Thingino Ingenic SoC cameras (e.g. Cinnado D1 T23N MIPS32le, 64 MiB RAM, 8 MiB flash).
 * Dynamically links against Thingino's mbedTLS 3.6.x (TLS 1.2/1.3 + X.509 Root CA pinning),
 * reads Prudynt RTSP config from /run/prudynt.json, and controls Pan/Tilt/Presets via Thingino's
 * native motors / ptz_presets / ptz_set_home binaries with zero shell execution.
 *
 * Subcommands:
 *   thingino-fusslink status [--conf P] [--status P]
 *   thingino-fusslink pair   [--conf P] [--status P] [--server URL] [--label NAME] [--ca-file P]
 *   thingino-fusslink set    [--conf P] [--status P] [--enabled 0|1] [--stream sd|hd] [--server URL] [--label NAME]
 *   thingino-fusslink unpair [--conf P] [--status P]
 *   thingino-fusslink daemon [--conf P] [--status P] [--prudynt-json P] [--thingino-json P] [--rtsp HOST:PORT] [--ca-file P] [--pid P] [--uid N]
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <linux/capability.h>
#include <math.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "cctv_crypto.h"
#include "cctv_udcp.h"
#include "fusslink_ca_bundle.h"

#include "mbedtls/ctr_drbg.h"
#include "mbedtls/entropy.h"
#include "mbedtls/error.h"
#include "mbedtls/platform_util.h"
#include "mbedtls/ssl.h"
#include "mbedtls/x509_crt.h"

#define fl_zeroize(p, n) mbedtls_platform_zeroize((p), (n))

#define DEFAULT_CONF_PATH     "/etc/fusslink.conf"
#define DEFAULT_PRUDYNT_JSON  "/run/prudynt.json"
#define FALLBACK_PRUDYNT_JSON "/etc/prudynt.json"
#define DEFAULT_THINGINO_JSON "/etc/thingino.json"
#define DEFAULT_MOTORS_BIN    "/usr/bin/motors"
#define DEFAULT_PRESETS_BIN   "/usr/sbin/ptz_presets"
#define DEFAULT_SET_HOME_BIN  "/usr/sbin/ptz_set_home"
#define DEFAULT_BULBCTL_BIN   "/usr/sbin/wyze-bulb-ctl"
#define DEFAULT_RESET_BIN     "/usr/sbin/cctv-factory-reset"
#define DEFAULT_REBOOT_BIN    "/sbin/reboot"
#define DEFAULT_EVENTS_FILE   "/run/fusslink/events.jsonl"
#define DEFAULT_STATUS_PATH   "/run/fusslink/status"
#define DEFAULT_PID_PATH      "/run/fusslink/pid"
#define DEFAULT_SERVER_URL    "https://fuss-cam.us"
#define MIN_CERT_YEAR         2026
#define WS_GUID               "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
#define AU_MAX                ((1u << 20) + (64u << 10))
#define RTSP_RX_CAP           (128 * 1024)
#define FMP4_SEG_HDR          108

static volatile sig_atomic_t g_stop   = 0;
static volatile sig_atomic_t g_reload = 0;
static int g_allow_custom_server      = 0;

struct thingino_ptz_cfg {
    const char *motors_bin;
    const char *presets_bin;
    const char *set_home_bin;
    const char *thingino_json;
};

struct thingino_udcp_cfg {
    const char *device_class;
    const char *platform;
    const char *model;
    const char *firmware;
    const char *bulbctl_bin;
    const char *reset_bin;
    const char *reboot_bin;
    const char *events_file;
    udcp_caps_t caps;
};

/* ------------------------------------------------------------------ UDCP v1 helpers */
static int udcp_exec_capture(const char *bin, char *const argv[], char *out, size_t outsz) {
    if (out && outsz > 0) out[0] = '\0';
    if (!bin || !bin[0] || access(bin, X_OK) != 0) return -1;
    int pfd[2] = { -1, -1 };
    if (out && outsz > 1) {
        if (pipe(pfd) != 0) return -1;
        (void)fcntl(pfd[0], F_SETFD, FD_CLOEXEC);
        (void)fcntl(pfd[1], F_SETFD, FD_CLOEXEC);
    }
    pid_t pid = fork();
    if (pid < 0) {
        if (pfd[0] >= 0) close(pfd[0]);
        if (pfd[1] >= 0) close(pfd[1]);
        return -1;
    }
    if (pid == 0) {
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, 0);
            if (pfd[1] < 0) dup2(devnull, 1);
            dup2(devnull, 2);
            if (devnull > 2) close(devnull);
        }
        if (pfd[1] >= 0) {
            if (pfd[1] != 1) dup2(pfd[1], 1);
            if (pfd[0] > 2) close(pfd[0]);
            if (pfd[1] > 2) close(pfd[1]);
        }
        execv(bin, argv);
        _exit(127);
    }
    if (pfd[1] >= 0) close(pfd[1]);
    int timed_out = 0;
    struct timespec ts_start;
    clock_gettime(CLOCK_MONOTONIC, &ts_start);
    int64_t deadline_ms = (int64_t)ts_start.tv_sec * 1000 + ts_start.tv_nsec / 1000000 + 5000;
    if (pfd[0] >= 0) {
        (void)fcntl(pfd[0], F_SETFL, O_NONBLOCK);
        size_t pos = 0;
        for (;;) {
            struct timespec ts_now;
            clock_gettime(CLOCK_MONOTONIC, &ts_now);
            int64_t rem = deadline_ms - ((int64_t)ts_now.tv_sec * 1000 + ts_now.tv_nsec / 1000000);
            if (rem <= 0) { timed_out = 1; break; }
            struct pollfd pf = { .fd = pfd[0], .events = POLLIN };
            int pr = poll(&pf, 1, (int)(rem > 500 ? 500 : rem));
            if (pr < 0 && errno == EINTR) continue;
            if (pr < 0) break;
            if (pr == 0) continue;
            ssize_t n = read(pfd[0], out + pos, outsz - 1 - pos);
            if (n < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)) continue;
            if (n <= 0) break;
            pos += (size_t)n;
            if (pos + 1 >= outsz) break;
        }
        out[pos] = '\0';
        close(pfd[0]);
    }
    int status = 0;
    if (timed_out) {
        (void)kill(pid, SIGKILL);
        while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
        return -1;
    }
    for (;;) {
        pid_t r = waitpid(pid, &status, WNOHANG);
        if (r == pid) break;
        if (r < 0 && errno == EINTR) continue;
        if (r < 0) return -1;
        struct timespec ts_now;
        clock_gettime(CLOCK_MONOTONIC, &ts_now);
        if ((int64_t)ts_now.tv_sec * 1000 + ts_now.tv_nsec / 1000000 >= deadline_ms) {
            (void)kill(pid, SIGKILL);
            while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
            return -1;
        }
        usleep(20000);
    }
    return (WIFEXITED(status) && WEXITSTATUS(status) == 0) ? 0 : -1;
}

static int udcp_json_get_str_simple(const char *json, const char *key, char *out, size_t outsz) {
    char pat[48];
    snprintf(pat, sizeof pat, "\"%s\"", key);
    const char *p = strstr(json, pat);
    if (!p) return -1;
    p = strchr(p + strlen(pat), ':');
    if (!p) return -1;
    p++;
    while (*p && isspace((unsigned char)*p)) p++;
    if (*p != '"') return -1;
    p++;
    size_t i = 0;
    while (*p && *p != '"' && i + 1 < outsz) {
        if (*p == '\\' && p[1]) p++;
        out[i++] = *p++;
    }
    out[i] = '\0';
    return 0;
}

static int udcp_json_get_bool_simple(const char *json, const char *key, int *val) {
    char pat[48];
    snprintf(pat, sizeof pat, "\"%s\"", key);
    const char *p = strstr(json, pat);
    if (!p) return -1;
    p = strchr(p + strlen(pat), ':');
    if (!p) return -1;
    p++;
    while (*p && isspace((unsigned char)*p)) p++;
    if (strncmp(p, "true", 4) == 0) { *val = 1; return 0; }
    if (strncmp(p, "false", 5) == 0) { *val = 0; return 0; }
    return -1;
}

static int udcp_json_get_i64_simple(const char *json, const char *key, int64_t *val) {
    char pat[48];
    snprintf(pat, sizeof pat, "\"%s\"", key);
    const char *p = strstr(json, pat);
    if (!p) return -1;
    p = strchr(p + strlen(pat), ':');
    if (!p) return -1;
    p++;
    while (*p && isspace((unsigned char)*p)) p++;
    if (*p != '-' && !isdigit((unsigned char)*p)) return -1;
    char *end = NULL;
    long long v = strtoll(p, &end, 10);
    if (!end || end == p) return -1;
    *val = (int64_t)v;
    return 0;
}

static int udcp_collect_state_json(const struct thingino_udcp_cfg *uc, char *out, size_t outsz) {
    udcp_state_t ust;
    memset(&ust, 0, sizeof ust);
    snprintf(ust.device_class, sizeof ust.device_class, "%s", uc->caps.device_class);
    ust.ts = (int64_t)time(NULL);

    char raw[1024];
    char *argv[] = { "wyze-bulb-ctl", "status", NULL };
    if (udcp_exec_capture(uc->bulbctl_bin, argv, raw, sizeof raw) == 0 && raw[0] == '{') {
        int b = 0;
        int64_t n = 0;
        if (udcp_json_get_bool_simple(raw, "floodlight", &b) == 0) {
            ust.has_floodlight = 1;
            ust.floodlight = b;
        }
        if (udcp_json_get_bool_simple(raw, "siren", &b) == 0) {
            ust.has_siren = 1;
            ust.siren = b;
        }
        (void)udcp_json_get_str_simple(raw, "ir_mode", ust.ir_mode, sizeof ust.ir_mode);
        (void)udcp_json_get_str_simple(raw, "front_led", ust.front_led, sizeof ust.front_led);
        if (udcp_json_get_i64_simple(raw, "wifi_rssi", &n) == 0) {
            ust.has_wifi_rssi = 1;
            ust.wifi_rssi = (int)n;
        }
        if (udcp_json_get_i64_simple(raw, "storage_pct", &n) == 0) {
            ust.has_storage = 1;
            ust.storage_pct = (int)n;
        }
        if (udcp_json_get_i64_simple(raw, "uptime_sec", &n) == 0) {
            ust.has_uptime = 1;
            ust.uptime_sec = n;
        }
    }
    return udcp_format_state(&ust, out, outsz);
}

static void udcp_exec_detached(const char *bin, char *const argv[], unsigned int delay_sec) {
    if (!bin || !bin[0] || access(bin, X_OK) != 0) return;
    pid_t pid = fork();
    if (pid == 0) {
        (void)setsid();
        int dn = open("/dev/null", O_RDWR);
        if (dn >= 0) {
            dup2(dn, 0);
            dup2(dn, 1);
            dup2(dn, 2);
            if (dn > 2) close(dn);
        }
        for (int fd = 3; fd < 64; fd++) close(fd);
        if (delay_sec > 0) sleep(delay_sec);
        execv(bin, argv);
        _exit(127);
    }
}

static int udcp_dispatch_ctrl(const struct thingino_udcp_cfg *uc, const char *json,
                              char *resp_out, size_t resp_sz,
                              int *state_changed_out, char *state_out, size_t state_sz) {
    if (state_changed_out) *state_changed_out = 0;
    if (state_out && state_sz > 0) state_out[0] = '\0';

    udcp_ctrl_req_t req;
    if (udcp_parse_ctrl(json, &req) != 0) {
        char req_id[65] = "", from[65] = "", ch[49] = "";
        (void)udcp_json_get_str_simple(json, "req_id", req_id, sizeof req_id);
        (void)udcp_json_get_str_simple(json, "from", from, sizeof from);
        (void)udcp_json_get_str_simple(json, "channel", ch, sizeof ch);
        char req_clean[65], from_clean[65], ch_clean[49];
        udcp_sanitize_id(req_id, req_clean, sizeof req_clean);
        udcp_sanitize_id(from, from_clean, sizeof from_clean);
        udcp_sanitize_id(ch, ch_clean, sizeof ch_clean);
        return udcp_format_ctrl_result(from_clean, req_clean, ch_clean, "", 0,
                                       "invalid_action", "Unsupported or malformed action",
                                       NULL, resp_out, resp_sz);
    }

    char err_code[32] = "";
    if (udcp_authorize_ctrl(&uc->caps, &req, err_code, sizeof err_code) != 0) {
        return udcp_format_ctrl_result(req.from, req.req_id, req.channel,
                                       udcp_action_name(req.action), 0,
                                       err_code, "Action denied", NULL, resp_out, resp_sz);
    }

    int ok = 1;
    const char *msg = "OK";
    char dummy[512];
    switch (req.action) {
        case UDCP_ACT_GET_STATE:
            msg = "State refreshed";
            break;
        case UDCP_ACT_SNAPSHOT:
            msg = "Snapshot ready";
            break;
        case UDCP_ACT_OTA_STATUS:
            msg = "Firmware healthy";
            break;
        case UDCP_ACT_FLOODLIGHT: {
            char *argv[] = { "wyze-bulb-ctl", "floodlight", req.val_on ? "on" : "off", NULL };
            if (udcp_exec_capture(uc->bulbctl_bin, argv, dummy, sizeof dummy) != 0) {
                ok = 0; msg = "Floodlight control failed";
            } else {
                msg = req.val_on ? "Floodlight ON" : "Floodlight OFF";
                if (state_changed_out) *state_changed_out = 1;
            }
            break;
        }
        case UDCP_ACT_IR_MODE: {
            char *argv[] = { "wyze-bulb-ctl", "ir", req.mode, NULL };
            if (udcp_exec_capture(uc->bulbctl_bin, argv, dummy, sizeof dummy) != 0) {
                ok = 0; msg = "IR mode change failed";
            } else {
                msg = "IR mode updated";
                if (state_changed_out) *state_changed_out = 1;
            }
            break;
        }
        case UDCP_ACT_FRONT_LED: {
            char *argv[] = { "wyze-bulb-ctl", "led", req.mode, NULL };
            if (udcp_exec_capture(uc->bulbctl_bin, argv, dummy, sizeof dummy) != 0) {
                ok = 0; msg = "Status LED update failed";
            } else {
                msg = "Status LED updated";
                if (state_changed_out) *state_changed_out = 1;
            }
            break;
        }
        case UDCP_ACT_SIREN: {
            char dur_s[16];
            snprintf(dur_s, sizeof dur_s, "%d", req.has_duration ? req.duration_sec : 15);
            char *argv_on[]  = { "wyze-bulb-ctl", "siren", "on", "--duration", dur_s, NULL };
            char *argv_off[] = { "wyze-bulb-ctl", "siren", "off", NULL };
            if (udcp_exec_capture(uc->bulbctl_bin, req.val_on ? argv_on : argv_off, dummy, sizeof dummy) != 0) {
                ok = 0; msg = "Siren control failed";
            } else {
                msg = req.val_on ? "Siren ON" : "Siren OFF";
                if (state_changed_out) *state_changed_out = 1;
            }
            break;
        }
        case UDCP_ACT_REBOOT: {
            char *argv[] = { "reboot", "-d", "2", NULL };
            udcp_exec_detached(uc->reboot_bin, argv, 1);
            msg = "Reboot scheduled";
            break;
        }
        case UDCP_ACT_FACTORY_RESET: {
            char *argv[] = { "cctv-factory-reset", "--delayed", NULL };
            udcp_exec_detached(uc->reset_bin, argv, 1);
            msg = "Factory reset scheduled";
            break;
        }
        default:
            ok = 0;
            snprintf(err_code, sizeof err_code, "ctrl_unsupported");
            msg = "Unsupported action";
            break;
    }

    char st_buf[1024] = "";
    const char *st_ptr = NULL;
    if (ok && udcp_collect_state_json(uc, st_buf, sizeof st_buf) > 0) {
        st_ptr = st_buf;
        if (state_out && state_sz > 0) snprintf(state_out, state_sz, "%s", st_buf);
    }
    return udcp_format_ctrl_result(req.from, req.req_id, req.channel,
                                   udcp_action_name(req.action), ok,
                                   ok ? "" : (err_code[0] ? err_code : "ctrl_failed"),
                                   msg, st_ptr, resp_out, resp_sz);
}

static int ptz_is_available(const struct thingino_ptz_cfg *pc) {
    return (pc && pc->motors_bin && pc->motors_bin[0] && access(pc->motors_bin, X_OK) == 0) ? 1 : 0;
}

static void on_term(int s) { (void)s; g_stop = 1; }
static void on_hup(int s)  { (void)s; g_reload = 1; }

void cctv_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fprintf(stderr, "thingino-fusslink: ");
    vfprintf(stderr, fmt, ap);
    fprintf(stderr, "\n");
    va_end(ap);
}

static int64_t mono_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000LL + ts.tv_nsec / 1000000LL;
}

static void be16_put(uint8_t *p, uint16_t v) { p[0] = (uint8_t)(v >> 8); p[1] = (uint8_t)v; }
static void be32_put(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);  p[3] = (uint8_t)v;
}
static void be64_put(uint8_t *p, uint64_t v) {
    be32_put(p, (uint32_t)(v >> 32));
    be32_put(p + 4, (uint32_t)v);
}
static uint16_t be16_get(const uint8_t *p) { return (uint16_t)((p[0] << 8) | p[1]); }
static uint32_t be32_get(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | p[3];
}

static void set_nonblock(int fd) {
    int fl = fcntl(fd, F_GETFL, 0);
    if (fl >= 0) fcntl(fd, F_SETFL, fl | O_NONBLOCK);
    int one = 1;
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
}

static int urandom_entropy(void *data, unsigned char *out, size_t len, size_t *olen) {
    (void)data;
    if (random_bytes(out, len) != 0) return MBEDTLS_ERR_ENTROPY_SOURCE_FAILED;
    *olen = len;
    return 0;
}

/* ------------------------------------------------------------------ config & status */
struct fl_config {
    int  enabled;
    char server[160];
    char label[48];
    char stream[8];         /* "sd" or "hd" */
    char cam_id[80];
    char device_secret[96];
};

struct fl_status {
    int      connected;
    int      streaming;
    int      claimed;
    char     state[32];
    char     pair_code[24];
    char     claim_url[224];
    int64_t  pair_expires_at;
    int      active_viewers;
    uint64_t frames_sent;
    uint64_t bytes_sent;
    char     last_error[160];
};

static void fl_clear_pair_code(struct fl_status *st) {
    st->pair_code[0] = 0;
    st->claim_url[0] = 0;
    st->pair_expires_at = 0;
}

static void sanitize_label(const char *in, char *out, size_t outsz) {
    size_t j = 0;
    for (size_t i = 0; in && in[i] && j + 1 < outsz; i++) {
        unsigned char c = (unsigned char)in[i];
        if (isalnum(c) || c == ' ' || c == '-' || c == '_' || c == '.' || c == '(' || c == ')') {
            out[j++] = (char)c;
        }
    }
    while (j > 0 && out[j - 1] == ' ') j--;
    out[j] = 0;
}

static int valid_cam_id(const char *s) {
    size_t n = s ? strlen(s) : 0;
    if (n < 4 || n > 64) return 0;
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)s[i];
        if (!(isalnum(c) || c == '_' || c == '-')) return 0;
    }
    return 1;
}

static int valid_device_secret(const char *s) {
    size_t n = s ? strlen(s) : 0;
    if (n < 16 || n > 90) return 0;
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)s[i];
        if (!(isalnum(c) || c == '_' || c == '-' || c == '.')) return 0;
    }
    return 1;
}

static int valid_pair_code(const char *s) {
    size_t n = s ? strlen(s) : 0;
    if (n < 4 || n > 20) return 0;
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)s[i];
        if (!(isalnum(c) || c == '-')) return 0;
    }
    return 1;
}

static int parse_url(const char *url, int *use_tls, char *host, size_t hsz, int *port, char *base_path, size_t psz) {
    if (!url || !url[0] || strlen(url) > 159) return -1;
    for (const char *q = url; *q; q++) {
        unsigned char c = (unsigned char)*q;
        if (c <= 0x20 || c >= 0x7f || c == '?' || c == '#' || c == '@') return -1;
    }
    const char *p = url;
    if (!strncmp(p, "https://", 8)) {
        *use_tls = 1; *port = 443; p += 8;
    } else if (!strncmp(p, "http://", 7)) {
        *use_tls = 0; *port = 80; p += 7;
    } else {
        return -1;
    }
    const char *slash = strchr(p, '/');
    size_t auth_len = slash ? (size_t)(slash - p) : strlen(p);
    if (auth_len == 0 || auth_len >= hsz) return -1;

    const char *colon = memchr(p, ':', auth_len);
    size_t host_len = colon ? (size_t)(colon - p) : auth_len;
    if (host_len == 0 || host_len >= hsz) return -1;
    memcpy(host, p, host_len);
    host[host_len] = 0;
    for (size_t i = 0; i < host_len; i++) {
        unsigned char c = (unsigned char)host[i];
        if (!(isalnum(c) || c == '.' || c == '-')) return -1;
    }
    if (colon) {
        const char *ps = colon + 1;
        size_t pl = auth_len - host_len - 1;
        if (pl == 0 || pl > 5) return -1;
        for (size_t i = 0; i < pl; i++) {
            if (!isdigit((unsigned char)ps[i])) return -1;
        }
        char pbuf[8];
        memcpy(pbuf, ps, pl);
        pbuf[pl] = 0;
        char *endptr = NULL;
        long pv = strtol(pbuf, &endptr, 10);
        if (!endptr || *endptr != '\0' || pv < 1 || pv > 65535) return -1;
        *port = (int)pv;
    }
    /* Plain HTTP is permitted ONLY for loopback test rigs with --allow-custom-server */
    if (!*use_tls && strcmp(host, "127.0.0.1") != 0 && strcmp(host, "localhost") != 0) {
        return -1;
    }
    char clean_path[96] = "";
    if (slash) {
        size_t sl = strlen(slash);
        if (sl >= sizeof clean_path || strstr(slash, "..")) return -1;
        for (size_t i = 0; i < sl; i++) {
            unsigned char c = (unsigned char)slash[i];
            if (!(isalnum(c) || c == '/' || c == '-' || c == '_' || c == '.')) return -1;
        }
        memcpy(clean_path, slash, sl + 1);
        while (sl > 0 && clean_path[sl - 1] == '/') clean_path[--sl] = 0;
    }
    if (!g_allow_custom_server) {
        if (!*use_tls || strcmp(host, "fuss-cam.us") != 0 || *port != 443 || clean_path[0] != 0) {
            return -1;
        }
    }
    if (base_path && psz > 0) {
        if (strlen(clean_path) >= psz) return -1;
        snprintf(base_path, psz, "%s", clean_path);
    }
    return 0;
}

static char *read_small_file(const char *path, size_t max_bytes) {
    if (!path || !path[0]) return NULL;
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    char *buf = malloc(max_bytes + 1);
    if (!buf) { fclose(f); return NULL; }
    size_t n = fread(buf, 1, max_bytes, f);
    fclose(f);
    buf[n] = 0;
    return buf;
}

static void default_cam_label(const char *thingino_json, char *out, size_t outsz) {
    (void)thingino_json;
    out[0] = 0;
    FILE *hf = fopen("/etc/hostname", "r");
    if (hf) {
        char hn[96] = "";
        if (fgets(hn, sizeof hn, hf)) {
            hn[strcspn(hn, "\r\n")] = 0;
            sanitize_label(hn, out, outsz);
        }
        fclose(hf);
    }
    if (!out[0]) {
        FILE *mf = fopen("/sys/class/net/wlan0/address", "r");
        if (mf) {
            char mac[32] = "";
            if (fgets(mac, sizeof mac, mf)) {
                char hex[16] = "";
                size_t j = 0;
                for (size_t i = 0; mac[i] && j + 1 < sizeof hex; i++) {
                    if (isxdigit((unsigned char)mac[i])) hex[j++] = (char)toupper((unsigned char)mac[i]);
                }
                if (j >= 4) snprintf(out, outsz, "Thingino-%s", hex + j - 4);
            }
            fclose(mf);
        }
    }
    if (!out[0]) snprintf(out, outsz, "Thingino-Cam");
}

struct prudynt_rtsp_info {
    int  port;
    char user[48];
    char pass[80];
    char path_hd[64];
    char path_sd[64];
};

static int json_extract_obj(const char *json, const char *key, char *out, size_t outsz);
static int json_get_str(const char *json, const char *key, char *out, size_t outsz);
static int json_get_int(const char *json, const char *key, int64_t *out);

static void sanitize_rtsp_ep(const char *raw, char *out, size_t outsz, const char *fallback) {
    char tmp[60];
    size_t j = 0;
    const char *p = raw;
    if (p) {
        while (*p == '/') p++;
        for (; *p && j + 1 < sizeof tmp; p++) {
            unsigned char c = (unsigned char)*p;
            if (isalnum(c) || c == '_' || c == '-' || c == '.' || c == '/') tmp[j++] = (char)c;
        }
    }
    tmp[j] = 0;
    if (!tmp[0] || strstr(tmp, "..")) snprintf(out, outsz, "/%s", fallback);
    else snprintf(out, outsz, "/%s", tmp);
}

static void load_prudynt_rtsp(const char *prudynt_json, struct prudynt_rtsp_info *ri) {
    memset(ri, 0, sizeof *ri);
    ri->port = 554;
    snprintf(ri->user, sizeof ri->user, "thingino");
    snprintf(ri->pass, sizeof ri->pass, "thingino");
    snprintf(ri->path_hd, sizeof ri->path_hd, "/ch0");
    snprintf(ri->path_sd, sizeof ri->path_sd, "/ch1");

    char *raw = read_small_file(prudynt_json, 65536);
    if (!raw && (!prudynt_json || strcmp(prudynt_json, FALLBACK_PRUDYNT_JSON) != 0)) {
        raw = read_small_file(FALLBACK_PRUDYNT_JSON, 65536);
    }
    if (!raw) return;

    char sec[4096];
    if (json_extract_obj(raw, "rtsp", sec, sizeof sec) == 0) {
        int64_t port = 0;
        if (json_get_int(sec, "port", &port) == 0 && port >= 1 && port <= 65535) ri->port = (int)port;
        (void)json_get_str(sec, "username", ri->user, sizeof ri->user);
        (void)json_get_str(sec, "password", ri->pass, sizeof ri->pass);
        fl_zeroize(sec, sizeof sec);
    }
    if (json_extract_obj(raw, "stream0", sec, sizeof sec) == 0) {
        char ep[64] = "";
        if (json_get_str(sec, "rtsp_endpoint", ep, sizeof ep) == 0) sanitize_rtsp_ep(ep, ri->path_hd, sizeof ri->path_hd, "ch0");
    }
    if (json_extract_obj(raw, "stream1", sec, sizeof sec) == 0) {
        char ep[64] = "";
        if (json_get_str(sec, "rtsp_endpoint", ep, sizeof ep) == 0) sanitize_rtsp_ep(ep, ri->path_sd, sizeof ri->path_sd, "ch1");
    }
    fl_zeroize(raw, strlen(raw));
    free(raw);
}

static void fl_config_defaults(struct fl_config *c) {
    memset(c, 0, sizeof *c);
    c->enabled = 0; /* Disabled by default until explicitly enabled (preserves LAN-only air-gap) */
    snprintf(c->server, sizeof c->server, "%s", DEFAULT_SERVER_URL);
    snprintf(c->stream, sizeof c->stream, "sd");
}

static void fl_config_load(const char *path, struct fl_config *c) {
    fl_config_defaults(c);
    FILE *f = fopen(path, "r");
    if (!f) return;
    char line[384];
    while (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = 0;
        if (!line[0] || line[0] == '#') continue;
        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq++ = 0;
        if (!strcmp(line, "enabled")) c->enabled = atoi(eq) ? 1 : 0;
        else if (!strcmp(line, "server") && eq[0]) {
            int tl = 0, pt = 0;
            char h[128], bp[96];
            if (parse_url(eq, &tl, h, sizeof h, &pt, bp, sizeof bp) == 0)
                snprintf(c->server, sizeof c->server, "%s", eq);
        } else if (!strcmp(line, "label")) sanitize_label(eq, c->label, sizeof c->label);
        else if (!strcmp(line, "stream") && (!strcmp(eq, "sd") || !strcmp(eq, "hd")))
            snprintf(c->stream, sizeof c->stream, "%s", eq);
        else if (!strcmp(line, "cam_id") && valid_cam_id(eq))
            snprintf(c->cam_id, sizeof c->cam_id, "%s", eq);
        else if (!strcmp(line, "device_secret") && valid_device_secret(eq))
            snprintf(c->device_secret, sizeof c->device_secret, "%s", eq);
    }
    fclose(f);
}

static int atomic_write_secret_file(const char *path, const void *data, size_t len, int do_fsync) {
    uint32_t rnd = 0;
    if (random_bytes(&rnd, sizeof rnd) != 0) rnd = (uint32_t)mono_ms();
    char tmp[320];
    int tn = snprintf(tmp, sizeof tmp, "%s.tmp.%ld.%08x", path, (long)getpid(), (unsigned)rnd);
    if (tn <= 0 || (size_t)tn >= sizeof tmp) return -1;
    int fd = open(tmp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) return -1;
    if (fchmod(fd, 0600) != 0) { close(fd); unlink(tmp); return -1; }
    const uint8_t *p = (const uint8_t *)data;
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, p + off, len - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            close(fd); unlink(tmp); return -1;
        }
        off += (size_t)w;
    }
    if (do_fsync && fsync(fd) != 0) { close(fd); unlink(tmp); return -1; }
    if (close(fd) != 0) { unlink(tmp); return -1; }
    if (rename(tmp, path) != 0) { unlink(tmp); return -1; }
    return 0;
}

static int fl_config_save(const char *path, const struct fl_config *c) {
    char buf[512];
    int n = snprintf(buf, sizeof buf,
                     "enabled=%d\nserver=%s\nlabel=%s\nstream=%s\ncam_id=%s\ndevice_secret=%s\n",
                     c->enabled ? 1 : 0, c->server, c->label, c->stream, c->cam_id, c->device_secret);
    if (n <= 0 || (size_t)n >= sizeof buf) return -1;
    int rc = atomic_write_secret_file(path, buf, (size_t)n, 1);
    fl_zeroize(buf, sizeof buf);
    return rc;
}

static void json_escape(const char *in, char *out, size_t outsz) {
    size_t j = 0;
    for (size_t i = 0; in && in[i] && j + 2 < outsz; i++) {
        unsigned char c = (unsigned char)in[i];
        if (c == '"' || c == '\\') { out[j++] = '\\'; out[j++] = (char)c; }
        else if (c < 0x20) out[j++] = ' ';
        else out[j++] = (char)c;
    }
    out[j] = 0;
}

static void do_format_status_json(const struct fl_config *c, const struct fl_status *st,
                                  int ptz_avail, char *out, size_t outsz) {
    char srv[220], lbl[96], cid[120], state[64], pc[48], cu[280], err[220];
    json_escape(c->server, srv, sizeof srv);
    json_escape(c->label, lbl, sizeof lbl);
    json_escape(c->cam_id, cid, sizeof cid);
    json_escape(st->state[0] ? st->state : (c->enabled ? (c->cam_id[0] ? "connecting" : "unpaired") : "disabled"),
                state, sizeof state);
    json_escape(st->claimed ? "" : st->pair_code, pc, sizeof pc);
    json_escape(st->claimed ? "" : st->claim_url, cu, sizeof cu);
    json_escape(st->last_error, err, sizeof err);
    snprintf(out, outsz,
             "{\"ok\":true,\"enabled\":%s,\"registered\":%s,\"connected\":%s,\"streaming\":%s,\"claimed\":%s,\"ptz_available\":%s,"
             "\"state\":\"%s\",\"server\":\"%s\",\"cam_id\":\"%s\",\"label\":\"%s\",\"stream\":\"%s\","
             "\"pair_code\":\"%s\",\"claim_url\":\"%s\",\"pair_expires_at\":%lld,"
             "\"active_viewers\":%d,\"frames_sent\":%llu,\"bytes_sent\":%llu,\"last_error\":\"%s\"}\n",
             c->enabled ? "true" : "false",
             (c->cam_id[0] && c->device_secret[0]) ? "true" : "false",
             st->connected ? "true" : "false",
             st->streaming ? "true" : "false",
             st->claimed ? "true" : "false",
             ptz_avail ? "true" : "false",
             state, srv, cid, lbl, c->stream,
             pc, cu, (long long)(st->claimed ? 0 : st->pair_expires_at),
             st->active_viewers,
             (unsigned long long)st->frames_sent,
             (unsigned long long)st->bytes_sent,
             err);
}

static void write_status_file(const char *status_path, const struct fl_config *c,
                              const struct fl_status *st, int ptz_avail) {
    if (!status_path || !status_path[0]) return;
    char buf[1536];
    do_format_status_json(c, st, ptz_avail, buf, sizeof buf);
    (void)atomic_write_secret_file(status_path, buf, strlen(buf), 0);
}

static void signal_daemon_reload(const char *pid_path) {
    FILE *f = fopen(pid_path, "r");
    if (!f) return;
    long pid = 0;
    if (fscanf(f, "%ld", &pid) == 1 && pid > 1) {
        (void)kill((pid_t)pid, SIGHUP);
    }
    fclose(f);
}

/* ------------------------------------------------------------------ tiny JSON readers */
/* Depth-aware key lookup matching ONLY depth-1 keys of the enclosing JSON object */
static const char *json_find_val(const char *json, const char *key) {
    if (!json || !key || !key[0]) return NULL;
    size_t klen = strlen(key);
    const char *p = json;
    while (*p && (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')) p++;
    if (*p != '{') return NULL;
    int depth = 0;
    int expect_key = 0;
    while (*p) {
        char ch = *p;
        if (ch == '"') {
            const char *start = p + 1;
            const char *q = start;
            while (*q && *q != '"') {
                if (*q == '\\' && q[1]) q += 2;
                else q++;
            }
            const char *after = (*q == '"') ? q + 1 : q;
            if (depth == 1 && expect_key && *q == '"') {
                const char *c = after;
                while (*c == ' ' || *c == '\t' || *c == '\r' || *c == '\n') c++;
                if (*c == ':') {
                    if ((size_t)(q - start) == klen && memcmp(start, key, klen) == 0) {
                        c++;
                        while (*c == ' ' || *c == '\t' || *c == '\r' || *c == '\n') c++;
                        return c;
                    }
                    expect_key = 0;
                }
            }
            p = after;
            continue;
        }
        if (ch == '{') {
            depth++;
            if (depth == 1) expect_key = 1;
        } else if (ch == '}') {
            depth--;
            if (depth <= 0) break;
        } else if (ch == '[') {
            depth++;
        } else if (ch == ']') {
            depth--;
            if (depth < 0) break;
        } else if (ch == ',' && depth == 1) {
            expect_key = 1;
        }
        p++;
    }
    return NULL;
}

static int json_get_str(const char *json, const char *key, char *out, size_t outsz) {
    const char *p = json_find_val(json, key);
    if (!p || *p != '"') return -1;
    p++;
    size_t j = 0;
    while (*p && *p != '"' && j + 1 < outsz) {
        if (*p == '\\' && p[1]) { p++; }
        out[j++] = *p++;
    }
    out[j] = 0;
    return 0;
}

static int json_get_int(const char *json, const char *key, int64_t *out) {
    const char *p = json_find_val(json, key);
    if (!p || !(*p == '-' || isdigit((unsigned char)*p))) return -1;
    char *end = NULL;
    int64_t v = (int64_t)strtoll(p, &end, 10);
    if (end == p) return -1;
    *out = v;
    return 0;
}

static int json_get_int_flex(const char *json, const char *key, int64_t *out) {
    const char *p = json_find_val(json, key);
    if (!p) return -1;
    int quoted = (*p == '"');
    if (quoted) p++;
    if (!(*p == '-' || isdigit((unsigned char)*p))) return -1;
    char *end = NULL;
    int64_t v = (int64_t)strtoll(p, &end, 10);
    if (end == p) return -1;
    if (quoted && *end != '"') return -1;
    *out = v;
    return 0;
}

static int json_get_double(const char *json, const char *key, double *out) {
    const char *p = json_find_val(json, key);
    if (!p || !(*p == '-' || *p == '+' || isdigit((unsigned char)*p) || *p == '.')) return -1;
    char *end = NULL;
    double v = strtod(p, &end);
    if (end == p || !isfinite(v)) return -1;
    *out = v;
    return 0;
}

static int json_get_bool(const char *json, const char *key, int *out) {
    const char *p = json_find_val(json, key);
    if (!p) return -1;
    if (!strncmp(p, "true", 4) && !isalnum((unsigned char)p[4])) { *out = 1; return 0; }
    if (!strncmp(p, "false", 5) && !isalnum((unsigned char)p[5])) { *out = 0; return 0; }
    return -1;
}

static int json_extract_delim(const char *p, char open_ch, char close_ch, char *out, size_t outsz) {
    if (!p || *p != open_ch) return -1;
    int depth = 0, in_str = 0, esc = 0;
    size_t j = 0;
    for (; *p; p++) {
        unsigned char c = (unsigned char)*p;
        if (c == 0x7f || (c < 0x20 && c != '\n' && c != '\r' && c != '\t')) return -1;
        char emit = (c == '\n' || c == '\r' || c == '\t') ? ' ' : (char)c;
        if (j + 1 >= outsz) return -1;
        out[j++] = emit;
        if (in_str) {
            if (esc) esc = 0;
            else if (c == '\\') esc = 1;
            else if (c == '"') in_str = 0;
        } else {
            if (c == '"') in_str = 1;
            else if (c == (unsigned char)open_ch) depth++;
            else if (c == (unsigned char)close_ch) {
                if (--depth == 0) { out[j] = 0; return 0; }
            }
        }
    }
    return -1;
}

static int json_extract_obj(const char *json, const char *key, char *out, size_t outsz) {
    const char *p = json_find_val(json, key);
    return json_extract_delim(p, '{', '}', out, outsz);
}

static int json_extract_array(const char *json, const char *key, char *out, size_t outsz) {
    const char *p = json_find_val(json, key);
    return json_extract_delim(p, '[', ']', out, outsz);
}

static void sanitize_id(const char *in, char *out, size_t outsz) {
    size_t lim = outsz > 49 ? 48 : (outsz ? outsz - 1 : 0);
    size_t j = 0;
    for (size_t i = 0; in && in[i] && j < lim; i++) {
        unsigned char c = (unsigned char)in[i];
        if (isalnum(c) || c == '_' || c == '.' || c == '-') out[j++] = (char)c;
    }
    out[j] = 0;
}

/* ------------------------------------------------------------------ TLS + TCP transport */
struct xport {
    int                    fd;
    int                    use_tls;
    mbedtls_ssl_context    ssl;
    mbedtls_ssl_config     conf;
    mbedtls_x509_crt       cacert;
    mbedtls_entropy_context entropy;
    mbedtls_ctr_drbg_context drbg;
};

static int bio_send(void *ctx, const unsigned char *buf, size_t len) {
    int fd = *(int *)ctx;
    ssize_t w = send(fd, buf, len, MSG_NOSIGNAL | MSG_DONTWAIT);
    if (w < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) return MBEDTLS_ERR_SSL_WANT_WRITE;
        return -1;
    }
    return (int)w;
}

static int bio_recv(void *ctx, unsigned char *buf, size_t len) {
    int fd = *(int *)ctx;
    ssize_t r = recv(fd, buf, len, MSG_DONTWAIT);
    if (r < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) return MBEDTLS_ERR_SSL_WANT_READ;
        return -1;
    }
    return (int)r;
}

static void xport_close(struct xport *xp) {
    if (xp->use_tls) {
        mbedtls_ssl_close_notify(&xp->ssl);
        mbedtls_ssl_free(&xp->ssl);
        mbedtls_ssl_config_free(&xp->conf);
        mbedtls_x509_crt_free(&xp->cacert);
        mbedtls_ctr_drbg_free(&xp->drbg);
        mbedtls_entropy_free(&xp->entropy);
    }
    if (xp->fd >= 0) close(xp->fd);
    xp->fd = -1;
    xp->use_tls = 0;
}

static int poll_retry(struct pollfd *fds, nfds_t nfds, int64_t deadline) {
    for (;;) {
        int64_t left = deadline - mono_ms();
        if (left <= 0) return 0;
        int pr = poll(fds, nfds, left > 60000 ? 60000 : (int)left);
        if (pr < 0 && errno == EINTR) continue;
        return pr;
    }
}

static int tcp_connect_timeout(const char *host, int port, int timeout_ms) {
    struct addrinfo hints, *res = NULL, *rp;
    memset(&hints, 0, sizeof hints);
    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;
    char pstr[16];
    snprintf(pstr, sizeof pstr, "%d", port);
    if (getaddrinfo(host, pstr, &hints, &res) != 0 || !res) return -1;

    int fd = -1;
    int64_t dl = mono_ms() + timeout_ms;
    for (rp = res; rp; rp = rp->ai_next) {
        fd = socket(rp->ai_family, rp->ai_socktype | SOCK_CLOEXEC, rp->ai_protocol);
        if (fd < 0) continue;
        set_nonblock(fd);
        int rc = connect(fd, rp->ai_addr, rp->ai_addrlen);
        if (rc == 0) break;
        if (errno == EINPROGRESS) {
            struct pollfd pfd = { .fd = fd, .events = POLLOUT };
            int pr = poll_retry(&pfd, 1, dl);
            int soerr = 0;
            socklen_t sl = sizeof soerr;
            if (pr > 0 && getsockopt(fd, SOL_SOCKET, SO_ERROR, &soerr, &sl) == 0 && soerr == 0) break;
        }
        close(fd);
        fd = -1;
    }
    freeaddrinfo(res);
    return fd;
}

struct xport_verify_ctx {
    int leaf_seen;
    int leaf_valid_to_year;
};

static int xport_verify_cb(void *data, mbedtls_x509_crt *crt, int depth, uint32_t *flags) {
    struct xport_verify_ctx *vc = (struct xport_verify_ctx *)data;
    if (depth == 0) {
        vc->leaf_seen = 1;
        vc->leaf_valid_to_year = crt->valid_to.year;
    }
    if (time(NULL) < 1700000000) {
        /* Unsynced RTC: tolerate BADCERT_FUTURE only if cert expires >= MIN_CERT_YEAR */
        if (crt->valid_to.year < MIN_CERT_YEAR) {
            *flags |= MBEDTLS_X509_BADCERT_EXPIRED;
        } else {
            *flags &= ~(uint32_t)MBEDTLS_X509_BADCERT_FUTURE;
        }
    }
    return 0;
}

static int xport_connect(struct xport *xp, const char *host, int port, int use_tls,
                         const char *ca_file, int timeout_ms, char *errbuf, size_t errsz) {
    memset(xp, 0, sizeof *xp);
    xp->fd = -1;
    int fd = tcp_connect_timeout(host, port, timeout_ms);
    if (fd < 0) {
        snprintf(errbuf, errsz, "TCP connect failed to %s:%d", host, port);
        return -1;
    }
    xp->fd = fd;
    xp->use_tls = use_tls;
    if (!use_tls) return 0;

    mbedtls_ssl_init(&xp->ssl);
    mbedtls_ssl_config_init(&xp->conf);
    mbedtls_x509_crt_init(&xp->cacert);
    mbedtls_entropy_init(&xp->entropy);
    mbedtls_ctr_drbg_init(&xp->drbg);

    mbedtls_entropy_add_source(&xp->entropy, urandom_entropy, NULL, 32, MBEDTLS_ENTROPY_SOURCE_STRONG);
    static const unsigned char pers[] = "cctv-fusslink";
    if (mbedtls_ctr_drbg_seed(&xp->drbg, mbedtls_entropy_func, &xp->entropy, pers, sizeof pers - 1) != 0) {
        snprintf(errbuf, errsz, "TLS RNG seed failed");
        xport_close(xp);
        return -1;
    }
    int ca_rc;
    if (ca_file && ca_file[0]) {
        ca_rc = mbedtls_x509_crt_parse_file(&xp->cacert, ca_file);
    } else {
        ca_rc = mbedtls_x509_crt_parse(&xp->cacert, (const unsigned char *)FUSSLINK_CA_PEM, sizeof(FUSSLINK_CA_PEM));
    }
    if (ca_rc != 0) {
        snprintf(errbuf, errsz, "Root CA parse failed (%d)", ca_rc);
        xport_close(xp);
        return -1;
    }
    if (mbedtls_ssl_config_defaults(&xp->conf, MBEDTLS_SSL_IS_CLIENT, MBEDTLS_SSL_TRANSPORT_STREAM,
                                    MBEDTLS_SSL_PRESET_DEFAULT) != 0) {
        snprintf(errbuf, errsz, "TLS config failed");
        xport_close(xp);
        return -1;
    }
    /* Verify full chain & hostname via callback (enforces >= MIN_CERT_YEAR when RTC unsynced) */
    struct xport_verify_ctx vctx = { 0, 0 };
    mbedtls_ssl_conf_authmode(&xp->conf, MBEDTLS_SSL_VERIFY_OPTIONAL);
    mbedtls_ssl_conf_verify(&xp->conf, xport_verify_cb, &vctx);
    mbedtls_ssl_conf_ca_chain(&xp->conf, &xp->cacert, NULL);
    mbedtls_ssl_conf_rng(&xp->conf, mbedtls_ctr_drbg_random, &xp->drbg);

    if (mbedtls_ssl_setup(&xp->ssl, &xp->conf) != 0 ||
        mbedtls_ssl_set_hostname(&xp->ssl, host) != 0) {
        snprintf(errbuf, errsz, "TLS setup/SNI failed");
        xport_close(xp);
        return -1;
    }
    mbedtls_ssl_set_bio(&xp->ssl, &xp->fd, bio_send, bio_recv, NULL);

    int64_t deadline = mono_ms() + timeout_ms;
    for (;;) {
        int rc = mbedtls_ssl_handshake(&xp->ssl);
        if (rc == 0) break;
        if (rc != MBEDTLS_ERR_SSL_WANT_READ && rc != MBEDTLS_ERR_SSL_WANT_WRITE) {
            snprintf(errbuf, errsz, "TLS handshake failed (-0x%04x)", (unsigned)(-rc));
            xport_close(xp);
            return -1;
        }
        struct pollfd pfd = { .fd = xp->fd, .events = (short)(rc == MBEDTLS_ERR_SSL_WANT_READ ? POLLIN : POLLOUT) };
        if (poll_retry(&pfd, 1, deadline) <= 0) {
            snprintf(errbuf, errsz, "TLS handshake timeout");
            xport_close(xp);
            return -1;
        }
    }
    /* Clear verify callback pointer before stack vctx goes out of scope */
    mbedtls_ssl_conf_verify(&xp->conf, NULL, NULL);

    uint32_t vflags = mbedtls_ssl_get_verify_result(&xp->ssl);
    if (!vctx.leaf_seen) {
        snprintf(errbuf, errsz, "TLS peer cert missing");
        xport_close(xp);
        return -1;
    }
    if (time(NULL) < 1700000000 && vctx.leaf_valid_to_year < MIN_CERT_YEAR) {
        snprintf(errbuf, errsz, "TLS peer cert expired (valid_to=%d < %d)", vctx.leaf_valid_to_year, MIN_CERT_YEAR);
        xport_close(xp);
        return -1;
    }
    if (vflags != 0) {
        snprintf(errbuf, errsz, "TLS cert verification failed (flags=0x%x)", vflags);
        xport_close(xp);
        return -1;
    }
    return 0;
}

static int xport_has_pending_rx(struct xport *xp) {
    return xp->use_tls && mbedtls_ssl_get_bytes_avail(&xp->ssl) > 0;
}

/* Returns: >0 bytes read, 0 EOF, -1 error, -2 WANT_READ, -3 WANT_WRITE */
static ssize_t xport_read_once(struct xport *xp, uint8_t *buf, size_t len) {
    if (!xp->use_tls) {
        ssize_t r = recv(xp->fd, buf, len, MSG_DONTWAIT);
        if (r < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) return -2;
        return r;
    }
    int r = mbedtls_ssl_read(&xp->ssl, buf, len);
    if (r == MBEDTLS_ERR_SSL_WANT_READ) return -2;
    if (r == MBEDTLS_ERR_SSL_WANT_WRITE) return -3;
    if (r == MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY) return 0;
    return r < 0 ? -1 : r;
}

static int xport_write_until(struct xport *xp, const uint8_t *buf, size_t len, int64_t deadline) {
    size_t off = 0;
    while (off < len) {
        ssize_t w;
        if (!xp->use_tls) {
            w = send(xp->fd, buf + off, len - off, MSG_NOSIGNAL | MSG_DONTWAIT);
            if (w < 0) {
                if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) {
                    struct pollfd pfd = { .fd = xp->fd, .events = POLLOUT };
                    if (poll_retry(&pfd, 1, deadline) <= 0) return -1;
                    continue;
                }
                return -1;
            }
        } else {
            int rc = mbedtls_ssl_write(&xp->ssl, buf + off, len - off);
            if (rc == MBEDTLS_ERR_SSL_WANT_READ || rc == MBEDTLS_ERR_SSL_WANT_WRITE) {
                struct pollfd pfd = { .fd = xp->fd, .events = (short)(rc == MBEDTLS_ERR_SSL_WANT_READ ? POLLIN : POLLOUT) };
                if (poll_retry(&pfd, 1, deadline) <= 0) return -1;
                continue;
            }
            if (rc <= 0) return -1;
            w = rc;
        }
        off += (size_t)w;
    }
    return 0;
}

static int xport_write_all(struct xport *xp, const uint8_t *buf, size_t len, int timeout_ms) {
    return xport_write_until(xp, buf, len, mono_ms() + timeout_ms);
}

static ssize_t xport_read_timeout(struct xport *xp, uint8_t *buf, size_t len, int timeout_ms) {
    int64_t deadline = mono_ms() + timeout_ms;
    for (;;) {
        ssize_t r = xport_read_once(xp, buf, len);
        if (r != -2 && r != -3) return r;
        struct pollfd pfd = { .fd = xp->fd, .events = (short)(r == -3 ? POLLOUT : POLLIN) };
        if (poll_retry(&pfd, 1, deadline) <= 0) return -2;
    }
}

/* ------------------------------------------------------------------ HTTP POST JSON */
static void decode_chunked_inplace(char *body) {
    char *src = body, *dst = body;
    while (*src) {
        char *end = NULL;
        unsigned long sz = strtoul(src, &end, 16);
        if (end == src) break;
        char *crlf = strstr(end, "\r\n");
        if (!crlf) break;
        src = crlf + 2;
        if (sz == 0) break;
        size_t avail = strlen(src);
        if (sz > avail) sz = avail;
        memmove(dst, src, sz);
        dst += sz;
        src += sz;
        if (src[0] == '\r' && src[1] == '\n') src += 2;
    }
    *dst = 0;
}

static int http_post_json(const char *server_url, const char *path, const char *json_body,
                          const char *ca_file, int *status_out, char *resp_body, size_t rsz,
                          char *errbuf, size_t errsz) {
    int use_tls = 1, port = 443;
    char host[128], base_path[96];
    if (parse_url(server_url, &use_tls, host, sizeof host, &port, base_path, sizeof base_path) != 0) {
        snprintf(errbuf, errsz, "invalid server URL");
        return -1;
    }
    struct xport xp;
    if (xport_connect(&xp, host, port, use_tls, ca_file, 8000, errbuf, errsz) != 0) return -1;

    char host_hdr[160];
    if ((use_tls && port != 443) || (!use_tls && port != 80)) {
        snprintf(host_hdr, sizeof host_hdr, "%s:%d", host, port);
    } else {
        snprintf(host_hdr, sizeof host_hdr, "%s", host);
    }
    char req[1536];
    int req_len = snprintf(req, sizeof req,
                           "POST %s%s HTTP/1.1\r\n"
                           "Host: %s\r\n"
                           "User-Agent: FussCamFirmware/1.0 (WYZE-BULBCAM-T41NQ)\r\n"
                           "Accept-Language: en-US\r\n"
                           "Content-Type: application/json\r\n"
                           "Content-Length: %zu\r\n"
                           "Connection: close\r\n\r\n%s",
                           base_path, path, host_hdr, strlen(json_body), json_body);
    if (req_len <= 0 || (size_t)req_len >= sizeof req ||
        xport_write_all(&xp, (const uint8_t *)req, (size_t)req_len, 8000) != 0) {
        fl_zeroize(req, sizeof req);
        snprintf(errbuf, errsz, "HTTP request send failed");
        xport_close(&xp);
        return -1;
    }
    fl_zeroize(req, sizeof req);

    char raw[8192];
    size_t got = 0;
    int64_t deadline = mono_ms() + 10000;
    while (got + 1 < sizeof raw) {
        int64_t left = deadline - mono_ms();
        if (left <= 0) break;
        ssize_t r = xport_read_timeout(&xp, (uint8_t *)raw + got, sizeof raw - 1 - got, (int)left);
        if (r == 0) break;
        if (r < 0) {
            fl_zeroize(raw, sizeof raw);
            snprintf(errbuf, errsz, "HTTP response read failed");
            xport_close(&xp);
            return -1;
        }
        got += (size_t)r;
    }
    raw[got] = 0;
    xport_close(&xp);

    char *sep = strstr(raw, "\r\n\r\n");
    if (!sep) {
        snprintf(errbuf, errsz, "malformed HTTP response");
        return -1;
    }
    *sep = 0;
    int st = 0;
    if (sscanf(raw, "HTTP/%*d.%*d %d", &st) != 1) {
        snprintf(errbuf, errsz, "missing HTTP status");
        return -1;
    }
    *status_out = st;
    snprintf(resp_body, rsz, "%s", sep + 4);
    if (strcasestr(raw, "Transfer-Encoding: chunked")) {
        decode_chunked_inplace(resp_body);
    }
    return 0;
}

/* ------------------------------------------------------------------ WebSocket client */
struct ws_conn {
    struct xport xp;
    uint8_t      rx[32768];
    size_t       rx_n;
    int          connected;
    int          want_write;
};

static int ws_accept_header_matches(const char *headers, const char *want_accept) {
    const char *p = strstr(headers, "\r\n");
    while (p) {
        p += 2;
        if (!*p) break;
        const char *eol = strstr(p, "\r\n");
        size_t len = eol ? (size_t)(eol - p) : strlen(p);
        if (len > 21 && !strncasecmp(p, "Sec-WebSocket-Accept:", 21)) {
            const char *v = p + 21;
            const char *ve = p + len;
            while (v < ve && (*v == ' ' || *v == '\t')) v++;
            while (ve > v && (ve[-1] == ' ' || ve[-1] == '\t')) ve--;
            size_t vl = (size_t)(ve - v);
            if (vl == strlen(want_accept) && memcmp(v, want_accept, vl) == 0) return 1;
            return 0;
        }
        p = eol;
    }
    return 0;
}

static int ws_connect_relay(struct ws_conn *ws, const struct fl_config *cfg, const char *ca_file,
                            int *http_status_out, char *errbuf, size_t errsz) {
    memset(ws, 0, sizeof *ws);
    ws->xp.fd = -1;
    *http_status_out = 0;

    if (!valid_cam_id(cfg->cam_id) || !valid_device_secret(cfg->device_secret)) {
        snprintf(errbuf, errsz, "invalid camera credentials");
        return -1;
    }
    int use_tls = 1, port = 443;
    char host[128], base_path[96];
    if (parse_url(cfg->server, &use_tls, host, sizeof host, &port, base_path, sizeof base_path) != 0) {
        snprintf(errbuf, errsz, "invalid server URL");
        return -1;
    }
    if (xport_connect(&ws->xp, host, port, use_tls, ca_file, 10000, errbuf, errsz) != 0) return -1;

    uint8_t rnd[16];
    char ws_key[32];
    if (random_bytes(rnd, sizeof rnd) != 0) {
        snprintf(errbuf, errsz, "RNG failed");
        xport_close(&ws->xp);
        return -1;
    }
    base64_encode(rnd, sizeof rnd, ws_key, sizeof ws_key);

    char host_hdr[160];
    if ((use_tls && port != 443) || (!use_tls && port != 80)) {
        snprintf(host_hdr, sizeof host_hdr, "%s:%d", host, port);
    } else {
        snprintf(host_hdr, sizeof host_hdr, "%s", host);
    }
    char req[1024];
    int n = snprintf(req, sizeof req,
                     "GET %s/v1/relay/%s?mode=ws_fmp4 HTTP/1.1\r\n"
                     "Host: %s\r\n"
                     "Upgrade: websocket\r\n"
                     "Connection: Upgrade\r\n"
                     "Sec-WebSocket-Key: %s\r\n"
                     "Sec-WebSocket-Version: 13\r\n"
                     "X-Device-Secret: %s\r\n"
                     "User-Agent: FussCamFirmware/1.0 (WYZE-BULBCAM-T41NQ)\r\n\r\n",
                     base_path, cfg->cam_id, host_hdr, ws_key, cfg->device_secret);
    int wr_rc = (n <= 0 || (size_t)n >= sizeof req) ? -1
                : xport_write_all(&ws->xp, (const uint8_t *)req, (size_t)n, 8000);
    fl_zeroize(req, sizeof req);
    if (wr_rc != 0) {
        snprintf(errbuf, errsz, "WSS upgrade send failed");
        xport_close(&ws->xp);
        return -1;
    }

    int64_t deadline = mono_ms() + 10000;
    char *eoh = NULL;
    while (!eoh && ws->rx_n + 1 < sizeof ws->rx) {
        int64_t left = deadline - mono_ms();
        if (left <= 0) break;
        ssize_t r = xport_read_timeout(&ws->xp, ws->rx + ws->rx_n, sizeof ws->rx - 1 - ws->rx_n, (int)left);
        if (r <= 0) break;
        ws->rx_n += (size_t)r;
        ws->rx[ws->rx_n] = 0;
        eoh = strstr((char *)ws->rx, "\r\n\r\n");
    }
    if (!eoh) {
        snprintf(errbuf, errsz, "WSS upgrade response timeout");
        xport_close(&ws->xp);
        return -1;
    }
    *eoh = 0;
    int st = 0;
    sscanf((char *)ws->rx, "HTTP/%*d.%*d %d", &st);
    *http_status_out = st;
    if (st != 101) {
        snprintf(errbuf, errsz, "WSS upgrade rejected (HTTP %d)", st);
        xport_close(&ws->xp);
        return -1;
    }

    /* Verify RFC 6455 Sec-WebSocket-Accept (exact case-sensitive Base64 header value) */
    char accept_in[128], want_accept[40];
    uint8_t dig[20];
    snprintf(accept_in, sizeof accept_in, "%s%s", ws_key, WS_GUID);
    sha1(accept_in, strlen(accept_in), dig);
    base64_encode(dig, 20, want_accept, sizeof want_accept);
    if (!ws_accept_header_matches((char *)ws->rx, want_accept)) {
        snprintf(errbuf, errsz, "WSS Sec-WebSocket-Accept mismatch");
        xport_close(&ws->xp);
        return -1;
    }

    size_t hdr_bytes = (size_t)((uint8_t *)(eoh + 4) - ws->rx);
    size_t rem = ws->rx_n - hdr_bytes;
    if (rem > 0) memmove(ws->rx, ws->rx + hdr_bytes, rem);
    ws->rx_n = rem;
    ws->connected = 1;
    ws->want_write = 0;
    return 0;
}

static void ws_close_conn(struct ws_conn *ws) {
    xport_close(&ws->xp);
    ws->connected = 0;
    ws->want_write = 0;
    ws->rx_n = 0;
}

static int ws_send_masked(struct ws_conn *ws, uint8_t opcode, const uint8_t *a, size_t an,
                          const uint8_t *b, size_t bn) {
    if (!ws->connected) return -1;
    int64_t deadline = mono_ms() + 6000;
    size_t total = an + bn;
    uint8_t hdr[14];
    size_t hl = 0;
    hdr[hl++] = (uint8_t)(0x80u | (opcode & 0x0fu));
    if (total < 126) {
        hdr[hl++] = (uint8_t)(0x80u | total);
    } else if (total < 65536) {
        hdr[hl++] = 0x80u | 126u;
        be16_put(hdr + hl, (uint16_t)total);
        hl += 2;
    } else {
        hdr[hl++] = 0x80u | 127u;
        be64_put(hdr + hl, (uint64_t)total);
        hl += 8;
    }
    uint8_t mask[4];
    if (random_bytes(mask, 4) != 0) return -1;
    memcpy(hdr + hl, mask, 4);
    hl += 4;
    if (xport_write_until(&ws->xp, hdr, hl, deadline) != 0) return -1;

    uint8_t chunk[4096];
    size_t pos = 0;
    const uint8_t *parts[2] = { a, b };
    size_t lens[2] = { an, bn };
    for (int pi = 0; pi < 2; pi++) {
        size_t off = 0;
        while (off < lens[pi]) {
            size_t take = lens[pi] - off;
            if (take > sizeof chunk) take = sizeof chunk;
            for (size_t i = 0; i < take; i++) {
                chunk[i] = parts[pi][off + i] ^ mask[(pos + i) & 3u];
            }
            if (xport_write_until(&ws->xp, chunk, take, deadline) != 0) return -1;
            off += take;
            pos += take;
        }
    }
    return 0;
}

static int ws_send_text(struct ws_conn *ws, const char *txt) {
    return ws_send_masked(ws, 0x01, (const uint8_t *)txt, strlen(txt), NULL, 0);
}

static int ws_try_decode_frame(struct ws_conn *ws, uint8_t *opcode_out, uint8_t *payload, size_t cap, size_t *plen_out) {
    if (ws->rx_n < 2) return 0;
    uint8_t b0 = ws->rx[0], b1 = ws->rx[1];
    uint8_t op = b0 & 0x0fu;
    int masked = (b1 & 0x80u) != 0;
    uint64_t plen = b1 & 0x7fu;
    size_t off = 2;
    if (plen == 126) {
        if (ws->rx_n < 4) return 0;
        plen = be16_get(ws->rx + 2);
        off = 4;
    } else if (plen == 127) {
        if (ws->rx_n < 10) return 0;
        plen = ((uint64_t)be32_get(ws->rx + 2) << 32) | be32_get(ws->rx + 6);
        off = 10;
    }
    if ((op & 0x08u) && plen > 125) return -1; /* RFC 6455 control frames <= 125 B */
    if (masked) off += 4;
    if (plen > sizeof ws->rx - 16) return -1;
    if (ws->rx_n < off + (size_t)plen) return 0;

    size_t copy = (size_t)plen < cap - 1 ? (size_t)plen : cap - 1;
    memcpy(payload, ws->rx + off, copy);
    if (masked) {
        const uint8_t *m = ws->rx + off - 4;
        for (size_t i = 0; i < copy; i++) payload[i] ^= m[i & 3u];
    }
    payload[copy] = 0;
    *opcode_out = op;
    *plen_out = copy;

    size_t frame_len = off + (size_t)plen;
    if (ws->rx_n > frame_len) memmove(ws->rx, ws->rx + frame_len, ws->rx_n - frame_len);
    ws->rx_n -= frame_len;
    return 1;
}

/* Decode buffered frames first, then pull bytes (non-blocking) if needed.
 * Returns: 1 = frame decoded, 0 = need more bytes, -1 = closed/error. */
static int ws_poll_frame(struct ws_conn *ws, uint8_t *opcode_out, uint8_t *payload, size_t cap, size_t *plen_out) {
    int dec = ws_try_decode_frame(ws, opcode_out, payload, cap, plen_out);
    if (dec != 0) return dec;
    ws->want_write = 0;
    if (ws->rx_n < sizeof ws->rx) {
        ssize_t r = xport_read_once(&ws->xp, ws->rx + ws->rx_n, sizeof ws->rx - ws->rx_n);
        if (r == -3) { ws->want_write = 1; return 0; }
        if (r == 0 || r == -1) return -1;
        if (r > 0) ws->rx_n += (size_t)r;
    }
    dec = ws_try_decode_frame(ws, opcode_out, payload, cap, plen_out);
    if (dec == 0 && ws->rx_n >= sizeof ws->rx) return -1;
    return dec;
}

/* ------------------------------------------------------------------ H.264 SPS & ISO BMFF fMP4 */
struct sps_info { uint16_t width, height; uint8_t profile_idc, constraint_flags, level_idc; };
struct bitr { const uint8_t *d; size_t pos, bits; int err; };

static uint32_t br_bits(struct bitr *b, int n) {
    uint32_t v = 0;
    for (int i = 0; i < n; i++) {
        if (b->pos >= b->bits) { b->err = 1; return 0; }
        v = (v << 1) | ((b->d[b->pos >> 3] >> (7 - (b->pos & 7))) & 1u);
        b->pos++;
    }
    return v;
}
static uint32_t br_ue(struct bitr *b) {
    int z = 0;
    while (!b->err && br_bits(b, 1) == 0) { if (++z > 31) { b->err = 1; return 0; } }
    return z ? (((1u << z) - 1u) + br_bits(b, z)) : 0;
}
static int32_t br_se(struct bitr *b) {
    uint32_t v = br_ue(b);
    return (v & 1u) ? (int32_t)((v + 1u) >> 1) : -(int32_t)(v >> 1);
}
static int is_high_profile(uint8_t p) {
    return p == 100 || p == 110 || p == 122 || p == 244 || p == 44 || p == 83 || p == 86 ||
           p == 118 || p == 128 || p == 138 || p == 139 || p == 134 || p == 135;
}
static int parse_sps(const uint8_t *sps, size_t n, struct sps_info *out) {
    if (n < 4 || (sps[0] & 0x1f) != 7 || n > 256) return -1;
    uint8_t rbsp[256];
    size_t rn = 0;
    for (size_t i = 1; i < n && rn < sizeof rbsp; i++) {
        if (i + 1 < n && sps[i - 1] == 0 && sps[i] == 0 && sps[i + 1] == 3 && rn >= 1 && rbsp[rn - 1] == 0) {
            rbsp[rn++] = 0; i++;
        } else rbsp[rn++] = sps[i];
    }
    struct bitr b = { rbsp, 0, rn * 8, 0 };
    out->profile_idc = (uint8_t)br_bits(&b, 8);
    out->constraint_flags = (uint8_t)br_bits(&b, 8);
    out->level_idc = (uint8_t)br_bits(&b, 8);
    (void)br_ue(&b);
    uint32_t chroma = 1, sep = 0;
    if (is_high_profile(out->profile_idc)) {
        chroma = br_ue(&b);
        if (chroma == 3) sep = br_bits(&b, 1);
        (void)br_ue(&b); (void)br_ue(&b); (void)br_bits(&b, 1);
        if (br_bits(&b, 1)) {
            int cnt = (chroma != 3) ? 8 : 12;
            for (int i = 0; i < cnt && !b.err; i++) {
                if (br_bits(&b, 1)) {
                    int sz = (i < 6) ? 16 : 64, last = 8, next = 8;
                    for (int j = 0; j < sz && !b.err; j++) {
                        if (next != 0) {
                            int32_t d = br_se(&b);
                            if (d < -128 || d > 127) { b.err = 1; break; }
                            next = (last + d + 256) & 255;
                        }
                        last = next ? next : last;
                    }
                }
            }
        }
    }
    (void)br_ue(&b);
    uint32_t poc = br_ue(&b);
    if (poc == 0) (void)br_ue(&b);
    else if (poc == 1) {
        (void)br_bits(&b, 1); (void)br_se(&b); (void)br_se(&b);
        uint32_t nr = br_ue(&b);
        for (uint32_t i = 0; i < nr && i < 256 && !b.err; i++) (void)br_se(&b);
    }
    (void)br_ue(&b);
    (void)br_bits(&b, 1);
    uint32_t w_mbs = br_ue(&b) + 1, h_map = br_ue(&b) + 1;
    uint32_t fm_only = br_bits(&b, 1);
    if (!fm_only) (void)br_bits(&b, 1);
    (void)br_bits(&b, 1);
    uint32_t cl = 0, cr = 0, ct = 0, cb = 0;
    if (br_bits(&b, 1)) { cl = br_ue(&b); cr = br_ue(&b); ct = br_ue(&b); cb = br_ue(&b); }
    if (b.err || w_mbs == 0 || w_mbs > 256 || h_map == 0 || h_map > 256 ||
        cl > 4096 || cr > 4096 || ct > 4096 || cb > 4096) return -1;
    uint32_t cat = sep ? 0 : chroma;
    uint32_t ux = (cat == 0) ? 1 : ((chroma == 1 || chroma == 2) ? 2 : 1);
    uint32_t uy = (cat == 0) ? (2 - fm_only) : ((chroma == 1 ? 2 : 1) * (2 - fm_only));
    uint32_t raw_w = w_mbs * 16u;
    uint32_t raw_h = (2u - fm_only) * h_map * 16u;
    uint32_t crop_x = (cl + cr) * ux;
    uint32_t crop_y = (ct + cb) * uy;
    if (crop_x >= raw_w || crop_y >= raw_h) return -1;
    uint32_t w = raw_w - crop_x;
    uint32_t h = raw_h - crop_y;
    if (w < 64 || w > 4096 || h < 64 || h > 4096) return -1;
    out->width = (uint16_t)w;
    out->height = (uint16_t)h;
    return 0;
}

struct bbuf { uint8_t *d; size_t n, cap; int err; };
static int bb_reserve(struct bbuf *b, size_t add) {
    if (b->err || add > SIZE_MAX - b->n) { b->err = 1; return -1; }
    if (b->n + add <= b->cap) return 0;
    size_t nc = b->cap ? b->cap * 2 : 1024;
    while (nc < b->n + add) {
        if (nc > SIZE_MAX / 2) { nc = b->n + add; break; }
        nc *= 2;
    }
    uint8_t *p = realloc(b->d, nc);
    if (!p) { b->err = 1; return -1; }
    b->d = p; b->cap = nc;
    return 0;
}
static void bb_put(struct bbuf *b, const void *src, size_t len) {
    if (bb_reserve(b, len) == 0) { memcpy(b->d + b->n, src, len); b->n += len; }
}
static void bb_u8(struct bbuf *b, uint8_t v)   { bb_put(b, &v, 1); }
static void bb_u16(struct bbuf *b, uint16_t v) { uint8_t t[2]; be16_put(t, v); bb_put(b, t, 2); }
static void bb_u32(struct bbuf *b, uint32_t v) { uint8_t t[4]; be32_put(t, v); bb_put(b, t, 4); }
static void bb_zeros(struct bbuf *b, size_t n) {
    if (bb_reserve(b, n) == 0) { memset(b->d + b->n, 0, n); b->n += n; }
}
static size_t box_begin(struct bbuf *b, const char tag[4]) {
    size_t pos = b->n; bb_u32(b, 0); bb_put(b, tag, 4); return pos;
}
static size_t fullbox_begin(struct bbuf *b, const char tag[4], uint8_t ver, uint32_t flags) {
    size_t pos = box_begin(b, tag); bb_u32(b, ((uint32_t)ver << 24) | (flags & 0xffffffu)); return pos;
}
static void box_end(struct bbuf *b, size_t pos) {
    if (!b->err && pos + 4 <= b->n) be32_put(b->d + pos, (uint32_t)(b->n - pos));
}

static size_t build_fmp4_init(const uint8_t *sps, size_t sps_n, const uint8_t *pps, size_t pps_n,
                              const struct sps_info *si, uint8_t **out_buf) {
    static const uint32_t matrix[9] = { 0x00010000u, 0, 0, 0, 0x00010000u, 0, 0, 0, 0x40000000u };
    struct bbuf b = { 0 };
    size_t ftyp = box_begin(&b, "ftyp");
    bb_put(&b, "isom", 4); bb_u32(&b, 512); bb_put(&b, "isomiso5iso6avc1mp41", 20);
    box_end(&b, ftyp);

    size_t moov = box_begin(&b, "moov");
    size_t mvhd = fullbox_begin(&b, "mvhd", 0, 0);
    bb_u32(&b, 0); bb_u32(&b, 0); bb_u32(&b, 90000); bb_u32(&b, 0);
    bb_u32(&b, 0x00010000u); bb_u16(&b, 0x0100u); bb_zeros(&b, 10);
    for (int i = 0; i < 9; i++) bb_u32(&b, matrix[i]);
    bb_zeros(&b, 24); bb_u32(&b, 2);
    box_end(&b, mvhd);

    size_t trak = box_begin(&b, "trak");
    size_t tkhd = fullbox_begin(&b, "tkhd", 0, 3);
    bb_u32(&b, 0); bb_u32(&b, 0); bb_u32(&b, 1); bb_u32(&b, 0); bb_u32(&b, 0);
    bb_zeros(&b, 8); bb_u16(&b, 0); bb_u16(&b, 0); bb_u16(&b, 0); bb_u16(&b, 0);
    for (int i = 0; i < 9; i++) bb_u32(&b, matrix[i]);
    bb_u32(&b, (uint32_t)si->width << 16); bb_u32(&b, (uint32_t)si->height << 16);
    box_end(&b, tkhd);

    size_t mdia = box_begin(&b, "mdia");
    size_t mdhd = fullbox_begin(&b, "mdhd", 0, 0);
    bb_u32(&b, 0); bb_u32(&b, 0); bb_u32(&b, 90000); bb_u32(&b, 0); bb_u16(&b, 0x55c4u); bb_u16(&b, 0);
    box_end(&b, mdhd);
    size_t hdlr = fullbox_begin(&b, "hdlr", 0, 0);
    bb_u32(&b, 0); bb_put(&b, "vide", 4); bb_zeros(&b, 12); bb_put(&b, "VideoHandler\0", 13);
    box_end(&b, hdlr);

    size_t minf = box_begin(&b, "minf");
    size_t vmhd = fullbox_begin(&b, "vmhd", 0, 1); bb_zeros(&b, 8); box_end(&b, vmhd);
    size_t dinf = box_begin(&b, "dinf");
    size_t dref = fullbox_begin(&b, "dref", 0, 0); bb_u32(&b, 1);
    size_t urlb = fullbox_begin(&b, "url ", 0, 1); box_end(&b, urlb);
    box_end(&b, dref); box_end(&b, dinf);

    size_t stbl = box_begin(&b, "stbl");
    size_t stsd = fullbox_begin(&b, "stsd", 0, 0); bb_u32(&b, 1);
    size_t avc1 = box_begin(&b, "avc1");
    bb_zeros(&b, 6); bb_u16(&b, 1); bb_zeros(&b, 16);
    bb_u16(&b, si->width); bb_u16(&b, si->height);
    bb_u32(&b, 0x00480000u); bb_u32(&b, 0x00480000u); bb_u32(&b, 0); bb_u16(&b, 1);
    bb_zeros(&b, 32); bb_u16(&b, 0x0018u); bb_u16(&b, 0xffffu);

    size_t avcc = box_begin(&b, "avcC");
    bb_u8(&b, 1); bb_u8(&b, sps[1]); bb_u8(&b, sps[2]); bb_u8(&b, sps[3]);
    bb_u8(&b, 0xffu); bb_u8(&b, 0xe1u);
    bb_u16(&b, (uint16_t)sps_n); bb_put(&b, sps, sps_n);
    bb_u8(&b, 1);
    bb_u16(&b, (uint16_t)pps_n); bb_put(&b, pps, pps_n);
    if (is_high_profile(sps[1])) {
        static const uint8_t ext[4] = { 0xfdu, 0xf8u, 0xf8u, 0x00u };
        bb_put(&b, ext, 4);
    }
    box_end(&b, avcc); box_end(&b, avc1); box_end(&b, stsd);

    size_t stts = fullbox_begin(&b, "stts", 0, 0); bb_u32(&b, 0); box_end(&b, stts);
    size_t stsc = fullbox_begin(&b, "stsc", 0, 0); bb_u32(&b, 0); box_end(&b, stsc);
    size_t stsz = fullbox_begin(&b, "stsz", 0, 0); bb_u32(&b, 0); bb_u32(&b, 0); box_end(&b, stsz);
    size_t stco = fullbox_begin(&b, "stco", 0, 0); bb_u32(&b, 0); box_end(&b, stco);
    box_end(&b, stbl); box_end(&b, minf); box_end(&b, mdia); box_end(&b, trak);

    size_t mvex = box_begin(&b, "mvex");
    size_t trex = fullbox_begin(&b, "trex", 0, 0);
    bb_u32(&b, 1); bb_u32(&b, 1); bb_u32(&b, 4500); bb_u32(&b, 0); bb_u32(&b, 0x01010000u);
    box_end(&b, trex); box_end(&b, mvex); box_end(&b, moov);

    if (b.err) {
        free(b.d);
        *out_buf = NULL;
        return 0;
    }
    *out_buf = b.d;
    return b.n;
}

static void build_fmp4_seg_hdr(uint8_t *o, uint32_t seq_num, uint64_t base_dts, uint32_t dur,
                               uint32_t sample_len, int is_key) {
    static const uint8_t tmpl[FMP4_SEG_HDR] = {
        0, 0, 0, 100, 'm', 'o', 'o', 'f',
        0, 0, 0, 16, 'm', 'f', 'h', 'd', 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 76, 't', 'r', 'a', 'f',
        0, 0, 0, 16, 't', 'f', 'h', 'd', 0, 2, 0, 0, 0, 0, 0, 1,
        0, 0, 0, 20, 't', 'f', 'd', 't', 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 32, 't', 'r', 'u', 'n', 0, 0, 7, 1, 0, 0, 0, 1, 0, 0, 0, 108,
        0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
        0, 0, 0, 0, 'm', 'd', 'a', 't' };
    memcpy(o, tmpl, sizeof tmpl);
    be32_put(o + 20, seq_num);
    be64_put(o + 60, base_dts);
    be32_put(o + 88, dur);
    be32_put(o + 92, sample_len);
    be32_put(o + 96, is_key ? 0x02000000u : 0x01010000u);
    be32_put(o + 100, sample_len + 8u);
}

/* ------------------------------------------------------------------ Local RTSP TCP -> fMP4 pump */
struct rtsp_pump {
    int       fd;
    int       playing;
    int       cseq;
    char      session[96];
    char      v_ctrl[256];
    char      www_auth[512];
    char      user[48];
    char      pass[80];
    uint32_t  digest_nc;
    uint8_t  *rx;
    size_t    rx_n;

    uint8_t   sps[256], pps[256];
    size_t    sps_n, pps_n;
    struct sps_info si;
    int       si_ok;
    uint8_t  *init_seg;
    size_t    init_n;
    int       init_sent;
    int       need_key;

    uint8_t  *au;
    size_t    au_n, au_cap;
    int       au_key, au_has_ts, fu_active, fu_is_key;
    uint32_t  au_ts, last_ts;
    int       has_last_ts;
    size_t    fu_len_off;

    uint32_t  fmp4_seq;
    uint64_t  fmp4_dts;
    int64_t   next_ka_ms;
};

static void rtsp_pump_close(struct rtsp_pump *p) {
    if (p->fd >= 0) close(p->fd);
    p->fd = -1;
    p->playing = 0;
    free(p->rx); p->rx = NULL; p->rx_n = 0;
    free(p->init_seg); p->init_seg = NULL; p->init_n = 0;
    free(p->au); p->au = NULL; p->au_n = p->au_cap = 0;
    p->sps_n = p->pps_n = 0;
    p->si_ok = 0;
    p->init_sent = 0;
    p->need_key = 1;
    p->au_key = p->au_has_ts = p->fu_active = p->fu_is_key = p->has_last_ts = 0;
    p->fmp4_seq = 0;
    p->fmp4_dts = 0;
    p->digest_nc = 0;
    p->www_auth[0] = 0;
    fl_zeroize(p->pass, sizeof p->pass);
}

static int rtsp_send_recv(int fd, const char *req, char *resp, size_t rsz, int timeout_ms, size_t *got_out) {
    if (got_out) *got_out = 0;
    size_t n = strlen(req), off = 0;
    int64_t dl = mono_ms() + timeout_ms;
    while (off < n) {
        ssize_t w = send(fd, req + off, n - off, MSG_NOSIGNAL | MSG_DONTWAIT);
        if (w < 0) {
            if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) {
                struct pollfd pfd = { .fd = fd, .events = POLLOUT };
                if (poll_retry(&pfd, 1, dl) <= 0) return -1;
                continue;
            }
            return -1;
        }
        off += (size_t)w;
    }
    size_t got = 0;
    size_t need = 0;
    while (got + 1 < rsz) {
        struct pollfd pfd = { .fd = fd, .events = POLLIN };
        if (poll_retry(&pfd, 1, dl) <= 0) break;
        ssize_t r = recv(fd, resp + got, rsz - 1 - got, MSG_DONTWAIT);
        if (r < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)) continue;
        if (r <= 0) break;
        got += (size_t)r;
        resp[got] = 0;
        if (!need) {
            char *eoh = memmem(resp, got, "\r\n\r\n", 4);
            if (eoh) {
                size_t cl = 0;
                char *clh = strcasestr(resp, "Content-Length:");
                if (clh && clh < eoh) cl = (size_t)strtoul(clh + 15, NULL, 10);
                need = (size_t)(eoh + 4 - resp) + cl;
            }
        }
        if (need && got >= need) break;
    }
    resp[got] = 0;
    if (got_out) *got_out = got;
    int code = 0;
    if (sscanf(resp, "RTSP/%*d.%*d %d", &code) != 1) return -1;
    return code;
}

static void parse_digest_param(const char *hdr, const char *key, char *out, size_t on) {
    out[0] = 0;
    size_t kl = strlen(key);
    for (const char *p = hdr; p && *p; p++) {
        if ((p == hdr || p[-1] == ' ' || p[-1] == ',') && !strncasecmp(p, key, kl) && p[kl] == '=') {
            p += kl + 1;
            int q = (*p == '"');
            if (q) p++;
            size_t i = 0;
            while (p[i] && (q ? p[i] != '"' : (p[i] != ',' && p[i] != ' ' && p[i] != '\r')) && i < on - 1) {
                out[i] = p[i]; i++;
            }
            out[i] = 0;
            return;
        }
    }
}

static void build_digest_hdr(const char *www_auth, const char *user, const char *pass,
                             const char *method, const char *uri, uint32_t nc, char *out, size_t on) {
    out[0] = 0;
    if (!www_auth || !pass[0]) return;
    const char *dg = strcasestr(www_auth, "Digest ");
    if (!dg) return;
    char realm[96], nonce[128], qop[32];
    parse_digest_param(dg + 7, "realm", realm, sizeof realm);
    parse_digest_param(dg + 7, "nonce", nonce, sizeof nonce);
    parse_digest_param(dg + 7, "qop", qop, sizeof qop);
    if (!nonce[0]) return;
    char a1[256], a2[256], ha1[33], ha2[33], resp[33], in[512];
    uint8_t dig[16];
    snprintf(a1, sizeof a1, "%s:%s:%s", user, realm, pass);
    md5(a1, strlen(a1), dig); hex_encode(dig, 16, ha1);
    fl_zeroize(a1, sizeof a1);
    snprintf(a2, sizeof a2, "%s:%s", method, uri);
    md5(a2, strlen(a2), dig); hex_encode(dig, 16, ha2);
    if (strstr(qop, "auth")) {
        uint8_t crnd[8];
        char cnonce[17] = "0123456789abcdef";
        if (random_bytes(crnd, sizeof crnd) == 0) hex_encode(crnd, sizeof crnd, cnonce);
        if (nc == 0) nc = 1;
        snprintf(in, sizeof in, "%s:%s:%08x:%s:auth:%s", ha1, nonce, (unsigned)nc, cnonce, ha2);
        md5(in, strlen(in), dig); hex_encode(dig, 16, resp);
        snprintf(out, on, "Authorization: Digest username=\"%s\", realm=\"%s\", nonce=\"%s\", uri=\"%s\", response=\"%s\", qop=auth, nc=%08x, cnonce=\"%s\"\r\n",
                 user, realm, nonce, uri, resp, (unsigned)nc, cnonce);
    } else {
        snprintf(in, sizeof in, "%s:%s:%s", ha1, nonce, ha2);
        md5(in, strlen(in), dig); hex_encode(dig, 16, resp);
        snprintf(out, on, "Authorization: Digest username=\"%s\", realm=\"%s\", nonce=\"%s\", uri=\"%s\", response=\"%s\"\r\n",
                 user, realm, nonce, uri, resp);
    }
    fl_zeroize(ha1, sizeof ha1);
    fl_zeroize(in, sizeof in);
}

static void pump_update_sps_pps(struct rtsp_pump *p, const uint8_t *nal, size_t n) {
    if (n == 0) return;
    uint8_t nt = nal[0] & 0x1fu;
    int changed = 0;
    if (nt == 7 && n <= sizeof p->sps && (n != p->sps_n || memcmp(p->sps, nal, n) != 0)) {
        memcpy(p->sps, nal, n); p->sps_n = n;
        p->si_ok = (parse_sps(p->sps, p->sps_n, &p->si) == 0);
        changed = 1;
    } else if (nt == 8 && n <= sizeof p->pps && (n != p->pps_n || memcmp(p->pps, nal, n) != 0)) {
        memcpy(p->pps, nal, n); p->pps_n = n;
        changed = 1;
    }
    if (changed && p->si_ok && p->sps_n > 0 && p->pps_n > 0) {
        free(p->init_seg);
        p->init_seg = NULL;
        p->init_n = build_fmp4_init(p->sps, p->sps_n, p->pps, p->pps_n, &p->si, &p->init_seg);
        p->init_sent = 0;
    }
}

static void parse_sdp_for_video(struct rtsp_pump *p, const char *sdp, const char *base_url) {
    int in_video = 0;
    snprintf(p->v_ctrl, sizeof p->v_ctrl, "%.220s/trackID=0", base_url);
    const char *line = sdp;
    while (line && *line) {
        const char *nl = strchr(line, '\n');
        size_t len = nl ? (size_t)(nl - line) : strlen(line);
        while (len > 0 && (line[len - 1] == '\r' || line[len - 1] == '\n')) len--;
        char tmp[512];
        size_t cp = len < sizeof tmp - 1 ? len : sizeof tmp - 1;
        memcpy(tmp, line, cp); tmp[cp] = 0;

        if (!strncmp(tmp, "m=", 2)) in_video = !strncmp(tmp, "m=video", 7);
        else if (in_video && !strncmp(tmp, "a=control:", 10)) {
            const char *c = tmp + 10;
            if (!strncmp(c, "rtsp://", 7)) snprintf(p->v_ctrl, sizeof p->v_ctrl, "%.250s", c);
            else if (c[0] == '/') snprintf(p->v_ctrl, sizeof p->v_ctrl, "%.250s", c);
            else snprintf(p->v_ctrl, sizeof p->v_ctrl, "%.180s/%.64s", base_url, c);
        } else if (in_video) {
            char *sp = strstr(tmp, "sprop-parameter-sets=");
            if (sp) {
                sp += 21;
                char *end = sp + strcspn(sp, "; \r\n");
                *end = 0;
                char *comma = strchr(sp, ',');
                uint8_t dec[256];
                if (comma) {
                    *comma++ = 0;
                    int n1 = base64_decode(sp, dec, sizeof dec);
                    if (n1 > 0) pump_update_sps_pps(p, dec, (size_t)n1);
                    int n2 = base64_decode(comma, dec, sizeof dec);
                    if (n2 > 0) pump_update_sps_pps(p, dec, (size_t)n2);
                }
            }
        }
        line = nl ? nl + 1 : NULL;
    }
}

static void build_rtsp_auth_hdr(const char *www_auth, const char *user, const char *pass,
                                const char *method, const char *uri, uint32_t nc,
                                char *out, size_t on) {
    out[0] = 0;
    if (!www_auth || !www_auth[0] || !pass || !pass[0]) return;
    if (strcasestr(www_auth, "Digest ")) {
        build_digest_hdr(www_auth, user, pass, method, uri, nc, out, on);
    } else if (strcasestr(www_auth, "Basic ")) {
        char raw[160], b64[256];
        snprintf(raw, sizeof raw, "%s:%s", user, pass);
        base64_encode((const uint8_t *)raw, strlen(raw), b64, sizeof b64);
        fl_zeroize(raw, sizeof raw);
        snprintf(out, on, "Authorization: Basic %s\r\n", b64);
        fl_zeroize(b64, sizeof b64);
    }
}

static int rtsp_pump_start(struct rtsp_pump *p, const char *rtsp_host, int rtsp_port_override,
                           const char *stream_mode, const char *prudynt_json) {
    rtsp_pump_close(p);
    p->rx = malloc(RTSP_RX_CAP);
    if (!p->rx) return -1;

    struct prudynt_rtsp_info ri;
    load_prudynt_rtsp(prudynt_json, &ri);
    int rtsp_port = rtsp_port_override > 0 ? rtsp_port_override : ri.port;
    snprintf(p->user, sizeof p->user, "%s", ri.user);
    snprintf(p->pass, sizeof p->pass, "%s", ri.pass);
    const char *path = !strcmp(stream_mode, "hd") ? ri.path_hd : ri.path_sd;

    p->fd = tcp_connect_timeout(rtsp_host, rtsp_port, 4000);
    if (p->fd < 0) { fl_zeroize(&ri, sizeof ri); rtsp_pump_close(p); return -1; }

    char url[192], req[1024], resp[4096], auth[512] = "";
    snprintf(url, sizeof url, "rtsp://%s:%d%s", rtsp_host, rtsp_port, path);
    fl_zeroize(&ri, sizeof ri);

    /* 1. DESCRIBE (with optional Digest or Basic 401 retry) */
    int code = 0;
    size_t got = 0;
    for (int attempt = 0; attempt < 2; attempt++) {
        snprintf(req, sizeof req,
                 "DESCRIBE %s RTSP/1.0\r\nCSeq: %d\r\nAccept: application/sdp\r\n%s\r\n",
                 url, ++p->cseq, auth);
        code = rtsp_send_recv(p->fd, req, resp, sizeof resp, 5000, &got);
        if (code == 401 && attempt == 0 && p->pass[0]) {
            char *wa = strcasestr(resp, "WWW-Authenticate:");
            if (wa) {
                snprintf(p->www_auth, sizeof p->www_auth, "%.*s", (int)strcspn(wa + 17, "\r\n"), wa + 17);
                build_rtsp_auth_hdr(p->www_auth, p->user, p->pass, "DESCRIBE", url, ++p->digest_nc, auth, sizeof auth);
                continue;
            }
        }
        break;
    }
    if (code != 200) { fl_zeroize(auth, sizeof auth); rtsp_pump_close(p); return -1; }
    char *sdp = memmem(resp, got, "\r\n\r\n", 4);
    if (sdp) parse_sdp_for_video(p, sdp + 4, url);

    /* 2. SETUP video interleaved TCP 0-1 */
    build_rtsp_auth_hdr(p->www_auth, p->user, p->pass, "SETUP", p->v_ctrl, ++p->digest_nc, auth, sizeof auth);
    snprintf(req, sizeof req,
             "SETUP %s RTSP/1.0\r\nCSeq: %d\r\nTransport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n%s\r\n",
             p->v_ctrl, ++p->cseq, auth);
    code = rtsp_send_recv(p->fd, req, resp, sizeof resp, 5000, &got);
    if (code != 200) { fl_zeroize(auth, sizeof auth); rtsp_pump_close(p); return -1; }
    char *sh = strcasestr(resp, "Session:");
    if (sh) {
        sh += 8;
        while (*sh == ' ') sh++;
        snprintf(p->session, sizeof p->session, "%.*s", (int)strcspn(sh, ";\r\n "), sh);
    }

    /* 3. PLAY */
    build_rtsp_auth_hdr(p->www_auth, p->user, p->pass, "PLAY", url, ++p->digest_nc, auth, sizeof auth);
    snprintf(req, sizeof req,
             "PLAY %s RTSP/1.0\r\nCSeq: %d\r\nSession: %s\r\nRange: npt=0.000-\r\n%s\r\n",
             url, ++p->cseq, p->session, auth);
    fl_zeroize(auth, sizeof auth);
    size_t play_got = 0;
    code = rtsp_send_recv(p->fd, req, resp, sizeof resp, 5000, &play_got);
    if (code != 200) { rtsp_pump_close(p); return -1; }

    /* Keep any interleaved RTP bytes (which contain 0x00 bytes!) arriving right after PLAY response */
    char *eoh = memmem(resp, play_got, "\r\n\r\n", 4);
    if (eoh) {
        size_t used = (size_t)(eoh + 4 - resp);
        if (play_got > used && play_got - used < RTSP_RX_CAP) {
            memcpy(p->rx, resp + used, play_got - used);
            p->rx_n = play_got - used;
        }
    }
    p->playing = 1;
    p->need_key = 1;
    p->next_ka_ms = mono_ms() + 20000;
    return 0;
}

static int au_ensure(struct rtsp_pump *p, size_t add) {
    if (p->au_n + add > AU_MAX) return -1;
    if (p->au_n + add <= p->au_cap) return 0;
    size_t nc = p->au_cap ? p->au_cap * 2 : 32768;
    while (nc < p->au_n + add) nc *= 2;
    if (nc > AU_MAX) nc = AU_MAX;
    uint8_t *nb = realloc(p->au, nc);
    if (!nb) return -1;
    p->au = nb; p->au_cap = nc;
    return 0;
}

static void au_append_nal(struct rtsp_pump *p, const uint8_t *nal, size_t n) {
    if (!n) return;
    uint8_t nt = nal[0] & 0x1fu;
    if (nt == 7 || nt == 8) { pump_update_sps_pps(p, nal, n); return; }
    if (nt == 5) p->au_key = 1;
    if (nt != 1 && nt != 5) return;
    if (au_ensure(p, 4 + n) != 0) return;
    be32_put(p->au + p->au_n, (uint32_t)n);
    memcpy(p->au + p->au_n + 4, nal, n);
    p->au_n += 4 + n;
}

static void fu_abort(struct rtsp_pump *p) {
    if (p->fu_active) {
        if (p->fu_len_off <= p->au_n) p->au_n = p->fu_len_off;
        p->fu_active = 0;
        p->fu_is_key = 0;
    }
}

static int pump_flush_au(struct rtsp_pump *p, struct ws_conn *ws, struct fl_status *st) {
    fu_abort(p);
    if (p->au_n == 0) {
        p->au_key = 0;
        return 0;
    }
    int rc = 0;
    if (p->init_seg && p->init_n > 0) {
        if (!p->init_sent) {
            if (ws_send_masked(ws, 0x02, p->init_seg, p->init_n, NULL, 0) != 0) rc = -1;
            else {
                p->init_sent = 1;
                st->bytes_sent += p->init_n;
            }
        }
        if (rc == 0 && (!p->need_key || p->au_key)) {
            p->need_key = 0;
            uint32_t dur = 4500;
            if (p->has_last_ts) {
                uint32_t dt = p->au_ts - p->last_ts;
                if (dt >= 900 && dt <= 90000) dur = dt;
            }
            p->last_ts = p->au_ts;
            p->has_last_ts = 1;

            uint8_t hdr[FMP4_SEG_HDR];
            build_fmp4_seg_hdr(hdr, ++p->fmp4_seq, p->fmp4_dts, dur, (uint32_t)p->au_n, p->au_key);
            p->fmp4_dts += dur;
            if (ws_send_masked(ws, 0x02, hdr, FMP4_SEG_HDR, p->au, p->au_n) != 0) rc = -1;
            else {
                st->frames_sent++;
                st->bytes_sent += FMP4_SEG_HDR + p->au_n;
            }
        }
    }
    p->au_n = 0;
    p->au_key = 0;
    p->fu_active = 0;
    p->fu_is_key = 0;
    return rc;
}

static int pump_handle_rtp(struct rtsp_pump *p, const uint8_t *pkt, size_t n,
                           struct ws_conn *ws, struct fl_status *st) {
    if (n < 12) return 0;
    size_t cc = pkt[0] & 0x0fu;
    int ext = (pkt[0] & 0x10u) != 0;
    int pad = (pkt[0] & 0x20u) != 0;
    int marker = (pkt[1] & 0x80u) != 0;
    uint32_t ts = be32_get(pkt + 4);
    size_t off = 12 + cc * 4;
    if (ext) {
        if (off + 4 > n) return 0;
        off += 4 + (size_t)be16_get(pkt + off + 2) * 4;
    }
    size_t end = n;
    if (pad && end > off) {
        uint8_t pl = pkt[end - 1];
        if (pl <= end - off) end -= pl;
    }
    if (off >= end) return 0;

    if (p->au_has_ts && ts != p->au_ts) {
        fu_abort(p);
        if (p->au_n > 0 && pump_flush_au(p, ws, st) != 0) return -1;
    }
    p->au_ts = ts;
    p->au_has_ts = 1;

    const uint8_t *pl = pkt + off;
    size_t plen = end - off;
    uint8_t ntype = pl[0] & 0x1fu;

    if (ntype >= 1 && ntype <= 23) {
        fu_abort(p);
        au_append_nal(p, pl, plen);
    } else if (ntype == 24) { /* STAP-A */
        fu_abort(p);
        size_t pos = 1;
        while (pos + 2 <= plen) {
            uint16_t sz = be16_get(pl + pos);
            pos += 2;
            if (pos + sz > plen) break;
            au_append_nal(p, pl + pos, sz);
            pos += sz;
        }
    } else if (ntype == 28 && plen >= 2) { /* FU-A */
        uint8_t fu_ind = pl[0], fu_hdr = pl[1];
        int start = (fu_hdr & 0x80u) != 0;
        int end_f = (fu_hdr & 0x40u) != 0;
        uint8_t nal_hdr = (uint8_t)((fu_ind & 0xe0u) | (fu_hdr & 0x1fu));
        if (start) {
            fu_abort(p);
            uint8_t inner = nal_hdr & 0x1fu;
            if ((inner == 1 || inner == 5) && au_ensure(p, 5 + plen - 2) == 0) {
                p->fu_len_off = p->au_n;
                be32_put(p->au + p->au_n, 0); /* zero length prefix immediately (H-3) */
                p->au_n += 4;
                p->au[p->au_n++] = nal_hdr;
                memcpy(p->au + p->au_n, pl + 2, plen - 2);
                p->au_n += plen - 2;
                p->fu_active = 1;
                p->fu_is_key = (inner == 5);
            }
        } else if (p->fu_active) {
            if (au_ensure(p, plen - 2) == 0) {
                memcpy(p->au + p->au_n, pl + 2, plen - 2);
                p->au_n += plen - 2;
            } else {
                fu_abort(p);
            }
        }
        /* Evaluate end_f independently of start so single-packet FU-A (S=1, E=1) finalizes cleanly */
        if (p->fu_active && end_f) {
            size_t nal_len = p->au_n - p->fu_len_off - 4;
            be32_put(p->au + p->fu_len_off, (uint32_t)nal_len);
            if (p->fu_is_key) p->au_key = 1;
            p->fu_active = 0;
            p->fu_is_key = 0;
        }
    }

    if (marker && p->au_n > 0 && !p->fu_active) {
        if (pump_flush_au(p, ws, st) != 0) return -1;
    }
    return 0;
}

static int rtsp_pump_service(struct rtsp_pump *p, struct ws_conn *ws, struct fl_status *st) {
    if (!p->playing || p->fd < 0) return 0;
    if (p->rx_n < RTSP_RX_CAP) {
        ssize_t r = recv(p->fd, p->rx + p->rx_n, RTSP_RX_CAP - p->rx_n, MSG_DONTWAIT);
        if (r == 0) return -1;
        if (r < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) return -1;
        if (r > 0) p->rx_n += (size_t)r;
    }

    size_t pos = 0;
    while (pos < p->rx_n) {
        if (p->rx[pos] == '$') {
            if (pos + 4 > p->rx_n) break;
            uint8_t ch = p->rx[pos + 1];
            uint16_t len = be16_get(p->rx + pos + 2);
            if (pos + 4 + len > p->rx_n) break;
            if (ch == 0) {
                if (pump_handle_rtp(p, p->rx + pos + 4, len, ws, st) != 0) return -2;
            }
            pos += 4 + len;
        } else {
            /* Skip RTSP keepalive reply lines cleanly */
            uint8_t *dol = memchr(p->rx + pos, '$', p->rx_n - pos);
            if (!dol) { pos = p->rx_n; break; }
            pos = (size_t)(dol - p->rx);
        }
    }
    if (pos > 0) {
        if (pos < p->rx_n) memmove(p->rx, p->rx + pos, p->rx_n - pos);
        p->rx_n -= pos;
    }

    int64_t now = mono_ms();
    if (now >= p->next_ka_ms && p->session[0]) {
        char auth[512] = "", ka[768];
        if (p->www_auth[0] && p->pass[0]) {
            build_rtsp_auth_hdr(p->www_auth, p->user, p->pass, "GET_PARAMETER", "*", ++p->digest_nc, auth, sizeof auth);
        }
        int kn = snprintf(ka, sizeof ka, "GET_PARAMETER * RTSP/1.0\r\nCSeq: %d\r\nSession: %s\r\n%s\r\n",
                          ++p->cseq, p->session, auth);
        fl_zeroize(auth, sizeof auth);
        if (kn > 0 && (size_t)kn < sizeof ka) (void)send(p->fd, ka, (size_t)kn, MSG_NOSIGNAL | MSG_DONTWAIT);
        p->next_ka_ms = now + 20000;
    }
    return 0;
}

/* ------------------------------------------------------------------ Native Thingino Motors PTZ */
struct ptz_state {
    int64_t deadman_ms;
    char    active_peer[64];
    pid_t   cal_pid;
    int     cal_active;
    int64_t cal_started_ms;
    int64_t cal_max_ms;
    int64_t cal_next_poll_ms;
};

struct thingino_motor_limits {
    int steps_pan;
    int steps_tilt;
    int speed_pan;
};

struct thingino_preset_item {
    int  id;
    int  x;
    int  y;
    char name[40];
};

static int run_argv_capture(const char *const argv[], char *out, size_t outsz, int timeout_ms) {
    if (out && outsz) out[0] = 0;
    if (!argv || !argv[0] || access(argv[0], X_OK) != 0) return -1;

    int pipefd[2] = { -1, -1 };
    if (pipe(pipefd) != 0) return -1;
    (void)fcntl(pipefd[0], F_SETFD, FD_CLOEXEC);
    (void)fcntl(pipefd[1], F_SETFD, FD_CLOEXEC);

    pid_t pid = fork();
    if (pid < 0) {
        close(pipefd[0]);
        close(pipefd[1]);
        return -1;
    }
    if (pid == 0) {
        close(pipefd[0]);
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            (void)dup2(devnull, STDIN_FILENO);
            (void)dup2(devnull, STDERR_FILENO);
            if (devnull > 2) close(devnull);
        }
        (void)dup2(pipefd[1], STDOUT_FILENO);
        if (pipefd[1] > 2) close(pipefd[1]);
        execv(argv[0], (char *const *)argv);
        _exit(127);
    }

    close(pipefd[1]);
    set_nonblock(pipefd[0]);
    int64_t dl = mono_ms() + (timeout_ms > 0 ? timeout_ms : 1500);
    size_t got = 0;
    for (;;) {
        int64_t rem = dl - mono_ms();
        if (rem <= 0) break;
        struct pollfd pfd = { .fd = pipefd[0], .events = POLLIN };
        int pr = poll(&pfd, 1, (int)(rem > 200 ? 200 : rem));
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (pr == 0) continue;
        char tmp[256];
        ssize_t r = read(pipefd[0], tmp, sizeof tmp);
        if (r > 0) {
            if (out && outsz > 1 && got + 1 < outsz) {
                size_t cp = (size_t)r;
                if (got + cp >= outsz) cp = outsz - 1 - got;
                memcpy(out + got, tmp, cp);
                got += cp;
                out[got] = 0;
            }
        } else if (r == 0) {
            break;
        } else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
            break;
        }
    }
    close(pipefd[0]);

    int wstatus = 0;
    pid_t wr = waitpid(pid, &wstatus, WNOHANG);
    if (wr == 0) {
        int64_t wdl = mono_ms() + 300;
        while ((wr = waitpid(pid, &wstatus, WNOHANG)) == 0 && mono_ms() < wdl) {
            usleep(10000);
        }
        if (wr == 0) {
            (void)kill(pid, SIGKILL);
            (void)waitpid(pid, &wstatus, 0);
            return -1;
        }
    }
    if (wr < 0) return -1;
    return (WIFEXITED(wstatus) && WEXITSTATUS(wstatus) == 0) ? 0 : -1;
}

static pid_t spawn_argv_bg(const char *const argv[]) {
    if (!argv || !argv[0] || access(argv[0], X_OK) != 0) return -1;
    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid == 0) {
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            (void)dup2(devnull, STDIN_FILENO);
            (void)dup2(devnull, STDOUT_FILENO);
            (void)dup2(devnull, STDERR_FILENO);
            if (devnull > 2) close(devnull);
        }
        execv(argv[0], (char *const *)argv);
        _exit(127);
    }
    return pid;
}

static int thingino_motor_pos(const struct thingino_ptz_cfg *pc, struct thingino_motor_limits *lim,
                              int *x_out, int *y_out, int *busy_out);

static int ptz_cal_running(const struct thingino_ptz_cfg *pc, struct ptz_state *ps, int force_poll) {
    if (!ps) return 0;
    if (ps->cal_pid > 0) {
        int wst = 0;
        pid_t r = waitpid(ps->cal_pid, &wst, WNOHANG);
        if (r == 0) return 1;
        ps->cal_pid = 0;
    }
    if (!ps->cal_active) return 0;
    int64_t now = mono_ms();
    if (now >= ps->cal_max_ms) {
        ps->cal_active = 0;
        return 0;
    }
    /* motors -r dispatches homing to motors-daemon and exits immediately; poll motors -j status */
    if (force_poll || now >= ps->cal_next_poll_ms) {
        ps->cal_next_poll_ms = now + 500;
        struct thingino_motor_limits lim = { .steps_pan = 3700, .steps_tilt = 1000, .speed_pan = 900 };
        int xp = 0, yp = 0, busy = 0;
        if (thingino_motor_pos(pc, &lim, &xp, &yp, &busy) == 0) {
            if (!busy && now - ps->cal_started_ms >= 600) {
                ps->cal_active = 0;
                return 0;
            }
        }
    }
    return ps->cal_active;
}

static void thingino_load_motor_limits(const char *thingino_json, struct thingino_motor_limits *lim) {
    lim->steps_pan = 3700;
    lim->steps_tilt = 1000;
    lim->speed_pan = 900;
    char *raw = read_small_file(thingino_json, 65536);
    if (!raw) return;
    char msec[8192];
    if (json_extract_obj(raw, "motors", msec, sizeof msec) == 0) {
        int64_t v = 0;
        if (json_get_int_flex(msec, "steps_pan", &v) == 0 && v >= 100 && v <= 100000) lim->steps_pan = (int)v;
        if (json_get_int_flex(msec, "steps_tilt", &v) == 0 && v >= 100 && v <= 100000) lim->steps_tilt = (int)v;
        if (json_get_int_flex(msec, "speed_pan", &v) == 0 && v >= 100 && v <= 2000) lim->speed_pan = (int)v;
    }
    free(raw);
}

static double step_to_norm(int pos, int max_steps) {
    if (max_steps <= 0) return 0.0;
    double n = 2.0 * (double)pos / (double)max_steps - 1.0;
    if (n < -1.0) n = -1.0;
    if (n > 1.0) n = 1.0;
    return n;
}

static int norm_to_step(double norm, int max_steps) {
    if (norm < -1.0) norm = -1.0;
    if (norm > 1.0) norm = 1.0;
    double s = ((norm + 1.0) * 0.5) * (double)max_steps;
    int iv = (int)llround(s);
    if (iv < 0) iv = 0;
    if (iv > max_steps) iv = max_steps;
    return iv;
}

static int thingino_motor_pos(const struct thingino_ptz_cfg *pc, struct thingino_motor_limits *lim,
                              int *x_out, int *y_out, int *busy_out) {
    *x_out = lim->steps_pan / 2;
    *y_out = lim->steps_tilt / 2;
    if (busy_out) *busy_out = 0;
    char buf[512];
    /* Thingino motors -i/-j outputs string-quoted ints: {"status":"0","xpos":"1850","ypos":"500",...} */
    const char *argv_j[] = { pc->motors_bin, "-j", NULL };
    if (run_argv_capture(argv_j, buf, sizeof buf, 1200) == 0 && buf[0]) {
        int64_t xp = 0, yp = 0, stv = 0, xm = 0, ym = 0;
        if (json_get_int_flex(buf, "xpos", &xp) == 0 && json_get_int_flex(buf, "ypos", &yp) == 0) {
            *x_out = (int)xp;
            *y_out = (int)yp;
            if (json_get_int_flex(buf, "xmax", &xm) == 0 && xm >= 100 && xm <= 100000) lim->steps_pan = (int)xm;
            if (json_get_int_flex(buf, "ymax", &ym) == 0 && ym >= 100 && ym <= 100000) lim->steps_tilt = (int)ym;
            if (busy_out) {
                int b = 0;
                if (json_get_int_flex(buf, "status", &stv) == 0) *busy_out = (stv == 1) ? 1 : 0;
                else if (json_get_bool(buf, "is_busy", &b) == 0) *busy_out = b;
            }
            return 0;
        }
    }
    const char *argv_p[] = { pc->motors_bin, "-p", NULL };
    if (run_argv_capture(argv_p, buf, sizeof buf, 1200) == 0 && buf[0]) {
        int xp = 0, yp = 0;
        if (sscanf(buf, "%d,%d", &xp, &yp) == 2 || sscanf(buf, "%d %d", &xp, &yp) == 2) {
            *x_out = xp;
            *y_out = yp;
            return 0;
        }
    }
    return -1;
}

static int thingino_load_presets(const char *thingino_json, struct thingino_preset_item *items,
                                 int max_items, int *has_home_out) {
    if (has_home_out) *has_home_out = 0;
    char *raw = read_small_file(thingino_json, 65536);
    if (!raw) return 0;
    char msec[8192], arr[4096];
    int count = 0;
    if (json_extract_obj(raw, "motors", msec, sizeof msec) == 0 &&
        json_extract_array(msec, "presets", arr, sizeof arr) == 0) {
        const char *p = arr;
        while (*p && count < max_items) {
            const char *ob = strchr(p, '{');
            if (!ob) break;
            char obj[512];
            if (json_extract_delim(ob, '{', '}', obj, sizeof obj) != 0) break;
            int64_t id = -1, px = 0, py = 0;
            if (json_get_int(obj, "id", &id) == 0) {
                (void)json_get_int(obj, "x", &px);
                (void)json_get_int(obj, "y", &py);
                if (id == 0 && has_home_out) {
                    *has_home_out = 1;
                } else if (id >= 1 && id <= 8) {
                    int dup = 0;
                    for (int k = 0; k < count; k++) {
                        if (items[k].id == (int)id) { dup = 1; break; }
                    }
                    if (!dup) {
                        items[count].id = (int)id;
                        items[count].x = (int)px;
                        items[count].y = (int)py;
                        char desc[40] = "";
                        if (json_get_str(obj, "description", desc, sizeof desc) == 0 && desc[0]) {
                            sanitize_label(desc, items[count].name, sizeof items[count].name);
                        } else {
                            snprintf(items[count].name, sizeof items[count].name, "Preset %d", (int)id);
                        }
                        count++;
                    }
                }
            }
            p = ob + strlen(obj);
        }
    }
    free(raw);
    return count;
}

static void thingino_format_presets_json(const struct thingino_preset_item *items, int count,
                                         const struct thingino_motor_limits *lim, char *out, size_t outsz) {
    size_t off = 0;
    out[off++] = '[';
    for (int i = 0; i < count; i++) {
        char nesc[84];
        json_escape(items[i].name, nesc, sizeof nesc);
        double pn = step_to_norm(items[i].x, lim->steps_pan);
        double tn = step_to_norm(items[i].y, lim->steps_tilt);
        int n = snprintf(out + off, outsz - off, "%s{\"token\":%d,\"name\":\"%s\",\"pan\":%.3f,\"tilt\":%.3f}",
                         i > 0 ? "," : "", items[i].id, nesc, pn, tn);
        if (n <= 0 || off + (size_t)n + 2 >= outsz) break;
        off += (size_t)n;
    }
    if (off + 1 < outsz) out[off++] = ']';
    out[off] = 0;
}

static void ptz_local_stop(const struct thingino_ptz_cfg *pc) {
    if (!ptz_is_available(pc)) return;
    char out[64];
    const char *argv[] = { pc->motors_bin, "-d", "s", NULL };
    (void)run_argv_capture(argv, out, sizeof out, 1000);
}

static void ptz_send_err(struct ws_conn *ws, const char *to, const char *req_id,
                         const char *action, const char *err_code) {
    char msg[384];
    snprintf(msg, sizeof msg,
             "{\"type\":\"ptz_result\",\"to\":\"%s\",\"req_id\":\"%s\",\"action\":\"%s\",\"ok\":false,\"error\":\"%s\"}",
             to, req_id, action, err_code);
    if (ws_send_text(ws, msg) != 0) ws->connected = 0;
}

static void handle_ptz_msg(struct ws_conn *ws, const char *json,
                           const struct thingino_ptz_cfg *pc, struct ptz_state *ps) {
    char raw_from[80] = "", raw_req[80] = "", raw_act[48] = "", scope[32] = "";
    char to[52] = "", req_id[52] = "", act[32] = "";
    (void)json_get_str(json, "from", raw_from, sizeof raw_from);
    (void)json_get_str(json, "req_id", raw_req, sizeof raw_req);
    (void)json_get_str(json, "action", raw_act, sizeof raw_act);
    (void)json_get_str(json, "scope", scope, sizeof scope);
    sanitize_id(raw_from, to, sizeof to);
    sanitize_id(raw_req, req_id, sizeof req_id);
    sanitize_id(raw_act, act, sizeof act);

    /* Defense-in-depth fail-closed scope enforcement */
    if (!scope[0] || !strcmp(scope, "view") || !strcmp(scope, "view_audio") ||
        (strcmp(scope, "owner") && strcmp(scope, "view_ptz") && strcmp(scope, "view_audio_ptz"))) {
        ptz_send_err(ws, to, req_id, act, "ptz_forbidden");
        return;
    }
    int owner_only = !strcmp(act, "set_home") || !strcmp(act, "preset_set") ||
                     !strcmp(act, "preset_remove") || !strcmp(act, "calibrate") ||
                     !strcmp(act, "calibrate_abort");
    if (owner_only && strcmp(scope, "owner") != 0) {
        ptz_send_err(ws, to, req_id, act, "owner_only");
        return;
    }

    if (!ptz_is_available(pc)) {
        ptz_send_err(ws, to, req_id, act, "ptz_unsupported");
        return;
    }

    struct thingino_motor_limits lim;
    thingino_load_motor_limits(pc->thingino_json, &lim);
    int cal_active = ptz_cal_running(pc, ps, 1);

    int have_pos = 0;
    double pan = 0.0, tilt = 0.0;
    int include_presets = 0;
    int include_cal = 0;
    int cal_flag = cal_active;
    int64_t rtok = 0;
    char cmd_out[256];

    if (!strcmp(act, "move")) {
        if (cal_active) { ptz_send_err(ws, to, req_id, act, "calibrating"); return; }
        char dir[24] = "";
        if (json_get_str(json, "dir", dir, sizeof dir) != 0) {
            ptz_send_err(ws, to, req_id, act, "invalid_action");
            return;
        }
        int sx = 0, sy = 0;
        if (!strcmp(dir, "left"))            { sx = -1; sy =  0; }
        else if (!strcmp(dir, "right"))      { sx =  1; sy =  0; }
        else if (!strcmp(dir, "up"))         { sx =  0; sy =  1; }
        else if (!strcmp(dir, "down"))       { sx =  0; sy = -1; }
        else if (!strcmp(dir, "up_left"))    { sx = -1; sy =  1; }
        else if (!strcmp(dir, "up_right"))   { sx =  1; sy =  1; }
        else if (!strcmp(dir, "down_left"))  { sx = -1; sy = -1; }
        else if (!strcmp(dir, "down_right")) { sx =  1; sy = -1; }
        else { ptz_send_err(ws, to, req_id, act, "invalid_action"); return; }

        double sp = 0.6;
        if (json_get_double(json, "speed", &sp) == 0) {
            if (sp < 0.1) sp = 0.1; else if (sp > 1.0) sp = 1.0;
        }
        int64_t tms = 1800;
        if (json_get_int(json, "timeout_ms", &tms) == 0) {
            if (tms < 300) tms = 300; else if (tms > 2500) tms = 2500;
        }
        int mspeed = (int)llround(250.0 + sp * (double)(lim.speed_pan > 300 ? lim.speed_pan - 250 : 650));
        /* Compute bounded relative travel matching timeout_ms so motor stops smoothly even before deadman */
        int dx = sx * (int)llround((double)lim.steps_pan * 0.22 * sp * ((double)tms / 1000.0));
        int dy = sy * (int)llround((double)lim.steps_tilt * 0.30 * sp * ((double)tms / 1000.0));
        if (sx != 0 && dx == 0) dx = sx * 20;
        if (sy != 0 && dy == 0) dy = sy * 15;
        char sp_s[16], x_s[24], y_s[24];
        snprintf(sp_s, sizeof sp_s, "%d", mspeed);
        snprintf(x_s, sizeof x_s, "%d", dx);
        snprintf(y_s, sizeof y_s, "%d", dy);
        const char *mv_argv[] = { pc->motors_bin, "-d", "g", "-s", sp_s, "-x", x_s, "-y", y_s, NULL };
        if (run_argv_capture(mv_argv, cmd_out, sizeof cmd_out, 1200) != 0) {
            ptz_send_err(ws, to, req_id, act, "camera_unreachable");
            return;
        }
        ps->deadman_ms = mono_ms() + tms + 300;
        snprintf(ps->active_peer, sizeof ps->active_peer, "%s", to);
    } else if (!strcmp(act, "stop")) {
        ps->deadman_ms = 0;
        ps->active_peer[0] = 0;
        ptz_local_stop(pc);
        int xp = 0, yp = 0;
        if (thingino_motor_pos(pc, &lim, &xp, &yp, NULL) == 0) {
            pan = step_to_norm(xp, lim.steps_pan);
            tilt = step_to_norm(yp, lim.steps_tilt);
            have_pos = 1;
        }
    } else if (!strcmp(act, "home")) {
        ps->deadman_ms = 0;
        ps->active_peer[0] = 0;
        int has_home = 0;
        struct thingino_preset_item tmp[8];
        (void)thingino_load_presets(pc->thingino_json, tmp, 8, &has_home);
        int rc = -1;
        if (has_home && pc->presets_bin && access(pc->presets_bin, X_OK) == 0) {
            const char *h_argv[] = { pc->presets_bin, "0", NULL };
            rc = run_argv_capture(h_argv, cmd_out, sizeof cmd_out, 1500);
        } else {
            char x_s[24], y_s[24];
            snprintf(x_s, sizeof x_s, "%d", lim.steps_pan / 2);
            snprintf(y_s, sizeof y_s, "%d", lim.steps_tilt / 2);
            const char *h_argv[] = { pc->motors_bin, "-d", "h", "-x", x_s, "-y", y_s, NULL };
            rc = run_argv_capture(h_argv, cmd_out, sizeof cmd_out, 1500);
        }
        if (rc != 0) { ptz_send_err(ws, to, req_id, act, "camera_unreachable"); return; }
        int xp = 0, yp = 0;
        if (thingino_motor_pos(pc, &lim, &xp, &yp, NULL) == 0) {
            pan = step_to_norm(xp, lim.steps_pan);
            tilt = step_to_norm(yp, lim.steps_tilt);
            have_pos = 1;
        }
    } else if (!strcmp(act, "set_home")) {
        if (cal_active) { ptz_send_err(ws, to, req_id, act, "calibrating"); return; }
        int rc = -1;
        if (pc->set_home_bin && access(pc->set_home_bin, X_OK) == 0) {
            const char *sh_argv[] = { pc->set_home_bin, NULL };
            rc = run_argv_capture(sh_argv, cmd_out, sizeof cmd_out, 1800);
        } else if (pc->presets_bin && access(pc->presets_bin, X_OK) == 0) {
            int xp = 0, yp = 0;
            if (thingino_motor_pos(pc, &lim, &xp, &yp, NULL) == 0) {
                char x_s[24], y_s[24];
                snprintf(x_s, sizeof x_s, "%d", xp);
                snprintf(y_s, sizeof y_s, "%d", yp);
                const char *sh_argv[] = { pc->presets_bin, "-a", "0", "Home", x_s, y_s, NULL };
                rc = run_argv_capture(sh_argv, cmd_out, sizeof cmd_out, 1800);
            }
        }
        if (rc != 0) { ptz_send_err(ws, to, req_id, act, "camera_unreachable"); return; }
        int xp = 0, yp = 0;
        if (thingino_motor_pos(pc, &lim, &xp, &yp, NULL) == 0) {
            pan = step_to_norm(xp, lim.steps_pan);
            tilt = step_to_norm(yp, lim.steps_tilt);
            have_pos = 1;
        }
    } else if (!strcmp(act, "abs")) {
        if (cal_active) { ptz_send_err(ws, to, req_id, act, "calibrating"); return; }
        ps->deadman_ms = 0;
        ps->active_peer[0] = 0;
        double np = 0.0, nt = 0.0;
        (void)json_get_double(json, "pan", &np);
        (void)json_get_double(json, "tilt", &nt);
        char x_s[24], y_s[24];
        snprintf(x_s, sizeof x_s, "%d", norm_to_step(np, lim.steps_pan));
        snprintf(y_s, sizeof y_s, "%d", norm_to_step(nt, lim.steps_tilt));
        const char *ab_argv[] = { pc->motors_bin, "-d", "h", "-x", x_s, "-y", y_s, NULL };
        if (run_argv_capture(ab_argv, cmd_out, sizeof cmd_out, 1500) != 0) {
            ptz_send_err(ws, to, req_id, act, "camera_unreachable");
            return;
        }
        int xp = 0, yp = 0;
        if (thingino_motor_pos(pc, &lim, &xp, &yp, NULL) == 0) {
            pan = step_to_norm(xp, lim.steps_pan);
            tilt = step_to_norm(yp, lim.steps_tilt);
            have_pos = 1;
        }
    } else if (!strcmp(act, "rel")) {
        if (cal_active) { ptz_send_err(ws, to, req_id, act, "calibrating"); return; }
        ps->deadman_ms = 0;
        ps->active_peer[0] = 0;
        double dxn = 0.0, dyn = 0.0;
        (void)json_get_double(json, "dx", &dxn);
        (void)json_get_double(json, "dy", &dyn);
        if (dxn < -1.0) dxn = -1.0; else if (dxn > 1.0) dxn = 1.0;
        if (dyn < -1.0) dyn = -1.0; else if (dyn > 1.0) dyn = 1.0;
        char x_s[24], y_s[24];
        snprintf(x_s, sizeof x_s, "%d", (int)llround(dxn * (double)lim.steps_pan * 0.5));
        snprintf(y_s, sizeof y_s, "%d", (int)llround(dyn * (double)lim.steps_tilt * 0.5));
        const char *rl_argv[] = { pc->motors_bin, "-d", "g", "-x", x_s, "-y", y_s, NULL };
        if (run_argv_capture(rl_argv, cmd_out, sizeof cmd_out, 1500) != 0) {
            ptz_send_err(ws, to, req_id, act, "camera_unreachable");
            return;
        }
        int xp = 0, yp = 0;
        if (thingino_motor_pos(pc, &lim, &xp, &yp, NULL) == 0) {
            pan = step_to_norm(xp, lim.steps_pan);
            tilt = step_to_norm(yp, lim.steps_tilt);
            have_pos = 1;
        }
    } else if (!strcmp(act, "status") || !strcmp(act, "preset_list")) {
        int xp = 0, yp = 0;
        if (thingino_motor_pos(pc, &lim, &xp, &yp, NULL) == 0) {
            pan = step_to_norm(xp, lim.steps_pan);
            tilt = step_to_norm(yp, lim.steps_tilt);
            have_pos = 1;
        }
        include_presets = 1;
        include_cal = 1;
    } else if (!strcmp(act, "preset_goto")) {
        if (cal_active) { ptz_send_err(ws, to, req_id, act, "calibrating"); return; }
        int64_t tok = 0;
        if (json_get_int(json, "token", &tok) != 0 || tok < 1 || tok > 8) {
            ptz_send_err(ws, to, req_id, act, "preset_not_found");
            return;
        }
        struct thingino_preset_item items[8];
        int cnt = thingino_load_presets(pc->thingino_json, items, 8, NULL);
        int found = 0;
        for (int i = 0; i < cnt; i++) {
            if (items[i].id == (int)tok) { found = 1; break; }
        }
        if (!found) { ptz_send_err(ws, to, req_id, act, "preset_not_found"); return; }
        ps->deadman_ms = 0;
        ps->active_peer[0] = 0;
        char t_s[8];
        snprintf(t_s, sizeof t_s, "%d", (int)tok);
        const char *pg_argv[] = { pc->presets_bin, t_s, NULL };
        if (run_argv_capture(pg_argv, cmd_out, sizeof cmd_out, 1500) != 0) {
            ptz_send_err(ws, to, req_id, act, "camera_unreachable");
            return;
        }
        int xp = 0, yp = 0;
        if (thingino_motor_pos(pc, &lim, &xp, &yp, NULL) == 0) {
            pan = step_to_norm(xp, lim.steps_pan);
            tilt = step_to_norm(yp, lim.steps_tilt);
            have_pos = 1;
        }
        rtok = tok;
        include_presets = 1;
    } else if (!strcmp(act, "preset_set")) {
        if (cal_active) { ptz_send_err(ws, to, req_id, act, "calibrating"); return; }
        struct thingino_preset_item items[8];
        int cnt = thingino_load_presets(pc->thingino_json, items, 8, NULL);
        int64_t tok = 0;
        if (json_get_int(json, "token", &tok) == 0) {
            if (tok < 1 || tok > 8) { ptz_send_err(ws, to, req_id, act, "preset_not_found"); return; }
        } else {
            int used[9] = { 0 };
            for (int i = 0; i < cnt; i++) used[items[i].id] = 1;
            for (int t = 1; t <= 8; t++) {
                if (!used[t]) { tok = t; break; }
            }
            if (tok == 0) { ptz_send_err(ws, to, req_id, act, "presets_full"); return; }
        }
        int xp = 0, yp = 0;
        if (thingino_motor_pos(pc, &lim, &xp, &yp, NULL) != 0) {
            ptz_send_err(ws, to, req_id, act, "camera_unreachable");
            return;
        }
        char t_s[8], nm[24], x_s[24], y_s[24];
        snprintf(t_s, sizeof t_s, "%d", (int)tok);
        snprintf(nm, sizeof nm, "Preset %d", (int)tok);
        snprintf(x_s, sizeof x_s, "%d", xp);
        snprintf(y_s, sizeof y_s, "%d", yp);
        const char *ps_argv[] = { pc->presets_bin, "-a", t_s, nm, x_s, y_s, NULL };
        if (run_argv_capture(ps_argv, cmd_out, sizeof cmd_out, 2000) != 0) {
            ptz_send_err(ws, to, req_id, act, "camera_unreachable");
            return;
        }
        pan = step_to_norm(xp, lim.steps_pan);
        tilt = step_to_norm(yp, lim.steps_tilt);
        have_pos = 1;
        rtok = tok;
        include_presets = 1;
    } else if (!strcmp(act, "preset_remove")) {
        int64_t tok = 0;
        if (json_get_int(json, "token", &tok) != 0 || tok < 1 || tok > 8) {
            ptz_send_err(ws, to, req_id, act, "preset_not_found");
            return;
        }
        struct thingino_preset_item items[8];
        int cnt = thingino_load_presets(pc->thingino_json, items, 8, NULL);
        int found = 0;
        for (int i = 0; i < cnt; i++) {
            if (items[i].id == (int)tok) { found = 1; break; }
        }
        if (!found) { ptz_send_err(ws, to, req_id, act, "preset_not_found"); return; }
        char t_s[8];
        snprintf(t_s, sizeof t_s, "%d", (int)tok);
        const char *pr_argv[] = { pc->presets_bin, "-r", t_s, NULL };
        if (run_argv_capture(pr_argv, cmd_out, sizeof cmd_out, 2000) != 0) {
            ptz_send_err(ws, to, req_id, act, "camera_unreachable");
            return;
        }
        rtok = tok;
        include_presets = 1;
    } else if (!strcmp(act, "calibrate")) {
        ps->deadman_ms = 0;
        ps->active_peer[0] = 0;
        if (!cal_active) {
            const char *cal_argv[] = { pc->motors_bin, "-r", NULL };
            pid_t cpid = spawn_argv_bg(cal_argv);
            if (cpid <= 0) { ptz_send_err(ws, to, req_id, act, "camera_unreachable"); return; }
            ps->cal_pid = cpid;
            ps->cal_active = 1;
            ps->cal_started_ms = mono_ms();
            ps->cal_max_ms = ps->cal_started_ms + 35000;
            ps->cal_next_poll_ms = ps->cal_started_ms + 600;
        }
        include_cal = 1;
        cal_flag = 1;
    } else if (!strcmp(act, "calibrate_abort")) {
        ps->deadman_ms = 0;
        ps->active_peer[0] = 0;
        if (ps->cal_pid > 0) {
            (void)kill(ps->cal_pid, SIGTERM);
            int wst = 0;
            int64_t wdl = mono_ms() + 250;
            pid_t wr = 0;
            while ((wr = waitpid(ps->cal_pid, &wst, WNOHANG)) == 0 && mono_ms() < wdl) {
                usleep(10000);
            }
            if (wr == 0) {
                (void)kill(ps->cal_pid, SIGKILL);
                (void)waitpid(ps->cal_pid, &wst, 0);
            }
            ps->cal_pid = 0;
        }
        ps->cal_active = 0;
        ps->cal_started_ms = 0;
        ps->cal_max_ms = 0;
        ptz_local_stop(pc);
        include_cal = 1;
        cal_flag = 0;
    } else {
        ptz_send_err(ws, to, req_id, act, "invalid_action");
        return;
    }

    char out[2048];
    int off = snprintf(out, sizeof out,
                       "{\"type\":\"ptz_result\",\"to\":\"%s\",\"req_id\":\"%s\",\"action\":\"%s\",\"ok\":true",
                       to, req_id, act);
    if (off <= 0 || (size_t)off >= sizeof out - 4) return;
    if (have_pos) {
        int n = snprintf(out + off, sizeof out - (size_t)off, ",\"pan\":%.3f,\"tilt\":%.3f", pan, tilt);
        if (n > 0 && (size_t)(off + n) < sizeof out - 4) off += n;
    }
    if (include_cal) {
        int n = snprintf(out + off, sizeof out - (size_t)off, ",\"calibrating\":%s", cal_flag ? "true" : "false");
        if (n > 0 && (size_t)(off + n) < sizeof out - 4) off += n;
    }
    if (rtok >= 1 && rtok <= 8) {
        int n = snprintf(out + off, sizeof out - (size_t)off, ",\"token\":%lld", (long long)rtok);
        if (n > 0 && (size_t)(off + n) < sizeof out - 4) off += n;
    }
    if (include_presets) {
        struct thingino_preset_item items[8];
        int cnt = thingino_load_presets(pc->thingino_json, items, 8, NULL);
        char pjson[1024];
        thingino_format_presets_json(items, cnt, &lim, pjson, sizeof pjson);
        int n = snprintf(out + off, sizeof out - (size_t)off, ",\"presets\":%s", pjson);
        if (n > 0 && (size_t)(off + n) < sizeof out - 4) off += n;
    }
    if ((size_t)off + 2 < sizeof out) {
        out[off++] = '}';
        out[off] = 0;
        if (ws_send_text(ws, out) != 0) ws->connected = 0;
    }
}

/* ------------------------------------------------------------------ Pairing helper */
static int do_pair_register(const char *conf_path, const char *status_path, const struct thingino_ptz_cfg *pc,
                            const char *ca_file, const char *override_server, const char *override_label,
                            struct fl_config *cfg_out, struct fl_status *st_out, char *errbuf, size_t errsz) {
    struct fl_config cfg;
    fl_config_load(conf_path, &cfg);
    if (override_server && override_server[0]) {
        int tl = 0, pt = 0;
        char h[128], bp[96];
        if (parse_url(override_server, &tl, h, sizeof h, &pt, bp, sizeof bp) != 0) {
            snprintf(errbuf, errsz, "invalid server URL");
            return -1;
        }
        snprintf(cfg.server, sizeof cfg.server, "%s", override_server);
    }
    if (override_label && override_label[0]) sanitize_label(override_label, cfg.label, sizeof cfg.label);
    if (!cfg.label[0]) default_cam_label(pc ? pc->thingino_json : NULL, cfg.label, sizeof cfg.label);

    int ptz_avail = ptz_is_available(pc);
    char lbl_esc[96], body[256], resp[2048];
    json_escape(cfg.label, lbl_esc, sizeof lbl_esc);
    snprintf(body, sizeof body, "{\"label\":\"%s\",\"stream_modes\":\"%s\"}",
             lbl_esc, ptz_avail ? "ws_fmp4,ptz" : "ws_fmp4");

    int http_st = 0;
    if (http_post_json(cfg.server, "/v1/cams/pair/start", body, ca_file, &http_st, resp, sizeof resp, errbuf, errsz) != 0) {
        return -1;
    }
    if (http_st != 200) {
        snprintf(errbuf, errsz, "pair/start returned HTTP %d", http_st);
        return -1;
    }

    char cam_id[80] = "", dev_sec[96] = "", pair_code[24] = "";
    int64_t exp_sec = 300;
    if (json_get_str(resp, "cam_id", cam_id, sizeof cam_id) != 0 ||
        json_get_str(resp, "device_secret", dev_sec, sizeof dev_sec) != 0 ||
        json_get_str(resp, "pair_code", pair_code, sizeof pair_code) != 0) {
        fl_zeroize(resp, sizeof resp);
        fl_zeroize(dev_sec, sizeof dev_sec);
        fl_zeroize(cfg.device_secret, sizeof cfg.device_secret);
        snprintf(errbuf, errsz, "pair/start response missing required fields");
        return -1;
    }
    if (!valid_cam_id(cam_id) || !valid_device_secret(dev_sec) || !valid_pair_code(pair_code)) {
        fl_zeroize(resp, sizeof resp);
        fl_zeroize(dev_sec, sizeof dev_sec);
        fl_zeroize(cfg.device_secret, sizeof cfg.device_secret);
        snprintf(errbuf, errsz, "pair/start response failed field validation");
        return -1;
    }
    (void)json_get_int(resp, "expires_in_sec", &exp_sec);
    fl_zeroize(resp, sizeof resp);
    if (exp_sec < 30 || exp_sec > 86400) exp_sec = 300;

    cfg.enabled = 1;
    snprintf(cfg.cam_id, sizeof cfg.cam_id, "%s", cam_id);
    snprintf(cfg.device_secret, sizeof cfg.device_secret, "%s", dev_sec);
    fl_zeroize(dev_sec, sizeof dev_sec);
    if (fl_config_save(conf_path, &cfg) != 0) {
        fl_zeroize(cfg.device_secret, sizeof cfg.device_secret);
        snprintf(errbuf, errsz, "failed saving %s", conf_path);
        return -1;
    }

    struct fl_status st;
    memset(&st, 0, sizeof st);
    snprintf(st.state, sizeof st.state, "pairing");
    snprintf(st.pair_code, sizeof st.pair_code, "%s", pair_code);
    snprintf(st.claim_url, sizeof st.claim_url, "%s/#claim=%s", cfg.server, pair_code);
    st.pair_expires_at = (int64_t)time(NULL) + exp_sec;
    write_status_file(status_path, &cfg, &st, ptz_avail);

    if (cfg_out) *cfg_out = cfg;
    fl_zeroize(cfg.device_secret, sizeof cfg.device_secret);
    if (st_out) *st_out = st;
    return 0;
}

static int drop_root_strict(int uid) {
    if (uid <= 0) return -1;
    struct __user_cap_header_struct h;
    struct __user_cap_data_struct d[2];
    memset(&h, 0, sizeof h);
    memset(d, 0, sizeof d);
    h.version = _LINUX_CAPABILITY_VERSION_3;
    d[0].permitted = d[0].effective = (1u << CAP_DAC_READ_SEARCH);
    if (prctl(PR_SET_KEEPCAPS, 1, 0, 0, 0) != 0) return -1;
    if (setgroups(0, NULL) != 0) return -1;
    if (setresgid((gid_t)uid, (gid_t)uid, (gid_t)uid) != 0) return -1;
    if (setresuid((uid_t)uid, (uid_t)uid, (uid_t)uid) != 0) return -1;
    if (syscall(SYS_capset, &h, d) != 0) return -1;
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0) return -1;
    if (setuid(0) == 0 || getuid() != (uid_t)uid || geteuid() != (uid_t)uid ||
        getgid() != (gid_t)uid || getegid() != (gid_t)uid) {
        return -1;
    }
    return 0;
}

static void fl_load_pairing_from_status(const char *status_path, const struct fl_config *cfg,
                                        struct fl_status *st) {
    if (!cfg->cam_id[0]) {
        st->claimed = 0;
        fl_clear_pair_code(st);
        return;
    }
    if (!status_path || !status_path[0]) return;
    FILE *f = fopen(status_path, "r");
    if (!f) return;
    char buf[2048];
    size_t n = fread(buf, 1, sizeof buf - 1, f);
    buf[n] = 0;
    fclose(f);

    char file_cid[80] = "";
    if (json_get_str(buf, "cam_id", file_cid, sizeof file_cid) != 0 ||
        strcmp(file_cid, cfg->cam_id) != 0) {
        return;
    }
    int cl = 0;
    if (json_get_bool(buf, "claimed", &cl) == 0 && cl) {
        st->claimed = 1;
        fl_clear_pair_code(st);
        return;
    }
    char pc[24] = "";
    int64_t exp = 0;
    (void)json_get_str(buf, "pair_code", pc, sizeof pc);
    (void)json_get_int(buf, "pair_expires_at", &exp);
    if (pc[0] && valid_pair_code(pc) && (exp == 0 || (int64_t)time(NULL) <= exp)) {
        st->claimed = 0;
        snprintf(st->pair_code, sizeof st->pair_code, "%s", pc);
        snprintf(st->claim_url, sizeof st->claim_url, "%s/#claim=%s", cfg->server, pc);
        st->pair_expires_at = exp;
    } else {
        fl_clear_pair_code(st);
    }
}

static void udcp_poll_events_jsonl(struct ws_conn *ws, const char *events_file, off_t *offset_io) {
    if (!ws || !ws->connected || !events_file || !events_file[0]) return;
    struct stat sb;
    if (stat(events_file, &sb) != 0) return;
    if (sb.st_size < *offset_io) *offset_io = 0;
    if (sb.st_size == *offset_io) return;

    int fd = open(events_file, O_RDONLY);
    if (fd < 0) return;
    if (lseek(fd, *offset_io, SEEK_SET) < 0) { close(fd); return; }
    char buf[2048];
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (n <= 0) return;
    buf[n] = '\0';
    char *last_nl = (char *)memrchr(buf, '\n', (size_t)n);
    if (!last_nl) {
        /* Skip overly long unterminated line only if buffer filled completely */
        if ((size_t)n >= sizeof(buf) - 1) *offset_io += n;
        return;
    }
    *last_nl = '\0';
    *offset_io += (off_t)((last_nl - buf) + 1);

    static int64_t s_last_sent_ts = 0;
    static char s_last_sent_id[64] = "";
    char *line = buf;
    while (line && *line) {
        char *nl = strchr(line, '\n');
        if (nl) *nl = '\0';
        char ev_type[32] = "", detail[128] = "", id[64] = "", iso[40] = "", clip[96] = "";
        int64_t ts = (int64_t)time(NULL);
        if (udcp_json_get_str_simple(line, "event", ev_type, sizeof ev_type) == 0 &&
            udcp_valid_event_type(ev_type)) {
            (void)udcp_json_get_str_simple(line, "detail", detail, sizeof detail);
            (void)udcp_json_get_str_simple(line, "id", id, sizeof id);
            (void)udcp_json_get_str_simple(line, "iso", iso, sizeof iso);
            (void)udcp_json_get_str_simple(line, "clip", clip, sizeof clip);
            (void)udcp_json_get_i64_simple(line, "ts", &ts);
            if (!id[0]) snprintf(id, sizeof id, "ev-%lld", (long long)ts);
            /* Prevent 200-event replay storm when events.jsonl is trimmed from 241->200 lines */
            if (ts < s_last_sent_ts || (ts == s_last_sent_ts && strcmp(id, s_last_sent_id) == 0)) {
                line = nl ? nl + 1 : NULL;
                continue;
            }
            char frame[512];
            if (udcp_format_cam_event(id, ts, iso, "", ev_type, detail, clip, frame, sizeof frame) > 0) {
                if (ws_send_text(ws, frame) != 0) { ws->connected = 0; return; }
                s_last_sent_ts = ts;
                snprintf(s_last_sent_id, sizeof s_last_sent_id, "%s", id);
            }
        }
        line = nl ? nl + 1 : NULL;
    }
}

/* ------------------------------------------------------------------ Daemon main loop */
static int run_daemon(const char *conf_path, const char *status_path, const char *prudynt_json,
                      const struct thingino_ptz_cfg *pc, const struct thingino_udcp_cfg *uc,
                      const char *rtsp_addr, const char *ca_file,
                      const char *pid_path, int drop_uid) {
    signal(SIGTERM, on_term);
    signal(SIGINT, on_term);
    signal(SIGHUP, on_hup);
    signal(SIGPIPE, SIG_IGN);

    char rtsp_host[64] = "127.0.0.1";
    int rtsp_port = 0; /* 0 = read from /run/prudynt.json (default 554) */
    if (rtsp_addr && rtsp_addr[0]) {
        const char *colon = strchr(rtsp_addr, ':');
        if (colon) {
            size_t hl = (size_t)(colon - rtsp_addr);
            if (hl > 0 && hl < sizeof rtsp_host) { memcpy(rtsp_host, rtsp_addr, hl); rtsp_host[hl] = 0; }
            int p = atoi(colon + 1);
            if (p >= 1 && p <= 65535) rtsp_port = p;
        } else {
            snprintf(rtsp_host, sizeof rtsp_host, "%s", rtsp_addr);
        }
    }

    if (drop_uid >= 0) {
        if (drop_root_strict(drop_uid) != 0) {
            cctv_log("FATAL: drop_root(%d) failed (%s) — refusing to continue privileged", drop_uid, strerror(errno));
            return 1;
        }
    }
    if (pid_path && pid_path[0]) {
        char pbuf[32];
        int pn = snprintf(pbuf, sizeof pbuf, "%ld\n", (long)getpid());
        if (pn > 0) (void)atomic_write_secret_file(pid_path, pbuf, (size_t)pn, 0);
    }

    int ptz_avail = ptz_is_available(pc);
    struct fl_status st;
    memset(&st, 0, sizeof st);
    char prev_cam_id[80] = "";
    int backoff_sec = 2;

    while (!g_stop) {
        g_reload = 0;
        ptz_avail = ptz_is_available(pc);
        struct fl_config cfg;
        fl_config_load(conf_path, &cfg);
        if (!cfg.label[0]) default_cam_label(pc->thingino_json, cfg.label, sizeof cfg.label);

        if (strcmp(prev_cam_id, cfg.cam_id) != 0) {
            st.claimed = 0;
            fl_clear_pair_code(&st);
            snprintf(prev_cam_id, sizeof prev_cam_id, "%s", cfg.cam_id);
        }
        fl_load_pairing_from_status(status_path, &cfg, &st);

        if (!cfg.enabled) {
            st.connected = 0; st.streaming = 0; st.active_viewers = 0;
            if (!cfg.cam_id[0]) {
                st.claimed = 0;
                fl_clear_pair_code(&st);
            }
            snprintf(st.state, sizeof st.state, "disabled");
            st.last_error[0] = 0;
            write_status_file(status_path, &cfg, &st, ptz_avail);
            for (int i = 0; i < 30 && !g_stop && !g_reload; i++) usleep(100000);
            continue;
        }

        /* Auto-registration when enabled without credentials (only if conf is writable; otherwise wait for UI pair) */
        if (!cfg.cam_id[0] || !cfg.device_secret[0]) {
            if (geteuid() != 0 && access(conf_path, W_OK) != 0) {
                st.connected = 0; st.streaming = 0; st.active_viewers = 0;
                snprintf(st.state, sizeof st.state, "unpaired");
                st.last_error[0] = 0;
                write_status_file(status_path, &cfg, &st, ptz_avail);
                for (int i = 0; i < 50 && !g_stop && !g_reload; i++) usleep(100000);
                continue;
            }
            char err[160] = "";
            cctv_log("no device credentials yet — registering with %s", cfg.server);
            if (do_pair_register(conf_path, status_path, pc, ca_file, NULL, NULL,
                                 &cfg, &st, err, sizeof err) != 0) {
                snprintf(st.state, sizeof st.state, "pair_error");
                snprintf(st.last_error, sizeof st.last_error, "%s", err);
                write_status_file(status_path, &cfg, &st, ptz_avail);
                cctv_log("auto-pair failed: %s (retrying in %ds)", err, backoff_sec);
                for (int i = 0; i < backoff_sec * 10 && !g_stop && !g_reload; i++) usleep(100000);
                backoff_sec = backoff_sec < 30 ? backoff_sec * 2 : 30;
                continue;
            }
            snprintf(prev_cam_id, sizeof prev_cam_id, "%s", cfg.cam_id);
            cctv_log("registered cam_id=%.12s (pairing code issued)", cfg.cam_id);
            backoff_sec = 2;
        }

        /* Connect WSS to fuss-cam.us relay plane */
        struct ws_conn ws;
        int http_st = 0;
        char err[160] = "";
        snprintf(st.state, sizeof st.state, "connecting");
        write_status_file(status_path, &cfg, &st, ptz_avail);

        if (ws_connect_relay(&ws, &cfg, ca_file, &http_st, err, sizeof err) != 0) {
            st.connected = 0; st.streaming = 0; st.active_viewers = 0;
            snprintf(st.state, sizeof st.state, (http_st == 401 || http_st == 404) ? "revoked" : "reconnecting");
            snprintf(st.last_error, sizeof st.last_error, "%s", err);
            write_status_file(status_path, &cfg, &st, ptz_avail);
            cctv_log("connect failed: %s (retry in %ds)", err, backoff_sec);
            for (int i = 0; i < backoff_sec * 10 && !g_stop && !g_reload; i++) usleep(100000);
            backoff_sec = backoff_sec < 30 ? backoff_sec * 2 : 30;
            continue;
        }

        int64_t conn_since = mono_ms();
        int revoked = 0;
        st.connected = 1;
        st.streaming = 0;
        st.active_viewers = 0;
        st.last_error[0] = 0;
        snprintf(st.state, sizeof st.state, "online");
        write_status_file(status_path, &cfg, &st, ptz_avail);
        cctv_log("connected to %s as cam_id=%.12s (standby, ptz=%d)", cfg.server, cfg.cam_id, ptz_avail);

        const char *caps_msg = ptz_avail
            ? "{\"type\":\"ptz_caps\",\"ptz\":true,\"presets\":8,\"home\":true,\"set_home\":true,\"calibrate\":true,\"abs_rel\":true}"
            : "{\"type\":\"ptz_caps\",\"ptz\":false}";
        if (ws_send_text(&ws, caps_msg) != 0) {
            ws.connected = 0;
        }
        if (ws.connected && uc) {
            char ucaps[1024], ustate[1024];
            if (udcp_format_caps(&uc->caps, NULL, ucaps, sizeof ucaps) > 0) {
                if (ws_send_text(&ws, ucaps) != 0) ws.connected = 0;
            }
            if (ws.connected && udcp_collect_state_json(uc, ustate, sizeof ustate) > 0) {
                if (ws_send_text(&ws, ustate) != 0) ws.connected = 0;
            }
        }
        off_t events_off = 0;
        if (uc && uc->events_file && uc->events_file[0]) {
            struct stat esb;
            if (stat(uc->events_file, &esb) == 0) events_off = esb.st_size;
        }

        struct rtsp_pump pump;
        memset(&pump, 0, sizeof pump);
        pump.fd = -1;

        struct ptz_state ptz_st;
        memset(&ptz_st, 0, sizeof ptz_st);

        int64_t next_ping_ms = mono_ms() + 20000;
        int64_t next_status_ms = mono_ms() + 3000;
        int64_t rtsp_idle_since = 0;
        int64_t rtsp_retry_at = 0;

        while (!g_stop && !g_reload && ws.connected) {
            /* Start local RTSP ONLY when at least one viewer is watching */
            int64_t now = mono_ms();
            if (now - conn_since >= 10000) backoff_sec = 2;
            (void)ptz_cal_running(pc, &ptz_st, 0);
            if (ptz_st.deadman_ms > 0 && now >= ptz_st.deadman_ms) {
                ptz_st.deadman_ms = 0;
                ptz_st.active_peer[0] = 0;
                ptz_local_stop(pc);
            }
            if (st.active_viewers > 0) {
                rtsp_idle_since = 0;
                if (!pump.playing && now >= rtsp_retry_at) {
                    if (rtsp_pump_start(&pump, rtsp_host, rtsp_port, cfg.stream, prudynt_json) == 0) {
                        st.streaming = 1;
                        snprintf(st.state, sizeof st.state, "streaming");
                        write_status_file(status_path, &cfg, &st, ptz_avail);
                        cctv_log("Prudynt RTSP pump started (%s stream=%s)", rtsp_host, cfg.stream);
                    } else {
                        rtsp_retry_at = now + 2000;
                    }
                }
            } else if (pump.playing) {
                if (!rtsp_idle_since) rtsp_idle_since = now;
                else if (now - rtsp_idle_since >= 3000) {
                    rtsp_pump_close(&pump);
                    st.streaming = 0;
                    snprintf(st.state, sizeof st.state, "online");
                    write_status_file(status_path, &cfg, &st, ptz_avail);
                    cctv_log("last viewer left — RTSP pump stopped (standby)");
                }
            }

            struct pollfd pfds[2];
            nfds_t nfds = 0;
            short ws_ev = POLLIN;
            if (ws.want_write) ws_ev |= POLLOUT;
            pfds[nfds++] = (struct pollfd){ .fd = ws.xp.fd, .events = ws_ev };
            if (pump.playing && pump.fd >= 0) {
                pfds[nfds++] = (struct pollfd){ .fd = pump.fd, .events = POLLIN };
            }
            int wait_ms = (xport_has_pending_rx(&ws.xp) || ws.rx_n >= 2) ? 0 : 100;
            if (wait_ms > 0 && ptz_st.deadman_ms > 0) {
                int64_t rem = ptz_st.deadman_ms - mono_ms();
                if (rem <= 0) wait_ms = 0;
                else if (rem < wait_ms) wait_ms = (int)rem;
            }
            int pr;
            do { pr = poll(pfds, nfds, wait_ms); } while (pr < 0 && errno == EINTR && !g_stop && !g_reload);

            /* 1. Handle WSS control messages */
            for (;;) {
                uint8_t op = 0;
                uint8_t pl[4096];
                size_t plen = 0;
                int fr = ws_poll_frame(&ws, &op, pl, sizeof pl, &plen);
                if (fr == 0) break;
                if (fr < 0) { ws.connected = 0; break; }
                if (op == 0x09) { /* ping -> pong (RFC 6455 <= 125 B) */
                    if (plen > 125) { ws.connected = 0; break; }
                    (void)ws_send_masked(&ws, 0x0a, pl, plen, NULL, 0);
                } else if (op == 0x08) { /* close */
                    uint16_t code = plen >= 2 ? be16_get(pl) : 1000;
                    cctv_log("WSS closed by server (code=%u)", code);
                    if (code == 4003) {
                        revoked = 1;
                        snprintf(st.last_error, sizeof st.last_error, "Camera unlinked or revoked (4003)");
                        snprintf(st.state, sizeof st.state, "revoked");
                    }
                    ws.connected = 0;
                    break;
                } else if (op == 0x01) { /* text JSON from RoomDO */
                    char mtype[40] = "";
                    if (json_get_str((char *)pl, "type", mtype, sizeof mtype) == 0) {
                        if (!strcmp(mtype, "welcome")) {
                            int64_t av = 0;
                            int cl = 0;
                            int changed = 0;
                            if (json_get_int((char *)pl, "active_viewers", &av) == 0 && av > 0) {
                                st.active_viewers = (int)av;
                                changed = 1;
                            }
                            if (json_get_bool((char *)pl, "claimed", &cl) == 0 && cl) {
                                if (!st.claimed || st.pair_code[0] || st.claim_url[0] || st.pair_expires_at != 0) {
                                    changed = 1;
                                }
                                st.claimed = 1;
                                fl_clear_pair_code(&st);
                            }
                            if (changed) write_status_file(status_path, &cfg, &st, ptz_avail);
                        } else if (!strcmp(mtype, "claimed")) {
                            st.claimed = 1;
                            fl_clear_pair_code(&st);
                            if (!st.streaming) snprintf(st.state, sizeof st.state, "online");
                            write_status_file(status_path, &cfg, &st, ptz_avail);
                            cctv_log("camera claimed on %s — cleared 5-minute pairing code", cfg.server);
                        } else if (!strcmp(mtype, "relay_viewer_join")) {
                            st.active_viewers++;
                            st.claimed = 1;
                            fl_clear_pair_code(&st);
                            if (pump.playing && pump.init_seg && pump.init_n > 0) {
                                pump.init_sent = 0;
                                pump.need_key = 1;
                            }
                            if (uc) {
                                char peer_raw[80] = "", peer_clean[65] = "", ucaps[1024], ustate[1024];
                                if (json_get_str((char *)pl, "peer_id", peer_raw, sizeof peer_raw) != 0) {
                                    (void)json_get_str((char *)pl, "from", peer_raw, sizeof peer_raw);
                                }
                                udcp_sanitize_id(peer_raw, peer_clean, sizeof peer_clean);
                                if (udcp_format_caps(&uc->caps, peer_clean[0] ? peer_clean : NULL,
                                                     ucaps, sizeof ucaps) > 0) {
                                    if (ws_send_text(&ws, ucaps) != 0) ws.connected = 0;
                                }
                                if (ws.connected && udcp_collect_state_json(uc, ustate, sizeof ustate) > 0) {
                                    if (ws_send_text(&ws, ustate) != 0) ws.connected = 0;
                                }
                            }
                            write_status_file(status_path, &cfg, &st, ptz_avail);
                        } else if (!strcmp(mtype, "viewer_leave")) {
                            int64_t rem = -1;
                            if (json_get_int((char *)pl, "remaining_viewers", &rem) == 0 && rem >= 0) {
                                st.active_viewers = (int)rem;
                            } else if (st.active_viewers > 0) {
                                st.active_viewers--;
                            }
                            char left_raw[80] = "", left_peer[52] = "";
                            if (json_get_str((char *)pl, "peer_id", left_raw, sizeof left_raw) != 0) {
                                (void)json_get_str((char *)pl, "from", left_raw, sizeof left_raw);
                            }
                            sanitize_id(left_raw, left_peer, sizeof left_peer);
                            if (ptz_st.deadman_ms > 0 &&
                                (st.active_viewers == 0 ||
                                 (left_peer[0] && ptz_st.active_peer[0] && !strcmp(left_peer, ptz_st.active_peer)))) {
                                ptz_st.deadman_ms = 0;
                                ptz_st.active_peer[0] = 0;
                                ptz_local_stop(pc);
                            }
                            write_status_file(status_path, &cfg, &st, ptz_avail);
                        } else if (!strcmp(mtype, "ptz")) {
                            handle_ptz_msg(&ws, (char *)pl, pc, &ptz_st);
                        } else if (!strcmp(mtype, "device_ctrl") && uc) {
                            char resp[1536], st_bcast[1024];
                            int st_changed = 0;
                            if (udcp_dispatch_ctrl(uc, (char *)pl, resp, sizeof resp,
                                                   &st_changed, st_bcast, sizeof st_bcast) > 0) {
                                if (ws_send_text(&ws, resp) != 0) ws.connected = 0;
                                if (ws.connected && st_changed && st_bcast[0]) {
                                    if (ws_send_text(&ws, st_bcast) != 0) ws.connected = 0;
                                }
                            }
                        }
                    }
                }
            }
            if (!ws.connected) break;

            /* 2. Pump RTSP H.264 -> fMP4 binary WSS frames */
            if (pump.playing) {
                int prc = rtsp_pump_service(&pump, &ws, &st);
                if (prc == -1) {
                    rtsp_pump_close(&pump);
                    st.streaming = 0;
                    rtsp_retry_at = mono_ms() + 2000;
                } else if (prc == -2) {
                    ws.connected = 0;
                    break;
                }
            }

            /* 3. Motor deadman check + keepalive ping + periodic status file refresh */
            now = mono_ms();
            (void)ptz_cal_running(pc, &ptz_st, 0);
            if (ptz_st.deadman_ms > 0 && now >= ptz_st.deadman_ms) {
                ptz_st.deadman_ms = 0;
                ptz_st.active_peer[0] = 0;
                ptz_local_stop(pc);
            }
            if (now >= next_ping_ms) {
                if (ws_send_text(&ws, "{\"type\":\"ping\"}") != 0) { ws.connected = 0; break; }
                next_ping_ms = now + 20000;
            }
            if (now >= next_status_ms) {
                if (uc && uc->events_file) {
                    udcp_poll_events_jsonl(&ws, uc->events_file, &events_off);
                }
                if (st.pair_expires_at > 0 && (int64_t)time(NULL) > st.pair_expires_at) {
                    st.pair_code[0] = 0;
                    st.claim_url[0] = 0;
                    st.pair_expires_at = 0;
                }
                write_status_file(status_path, &cfg, &st, ptz_avail);
                next_status_ms = now + 3000;
            }
        }

        if (ptz_st.deadman_ms > 0) {
            ptz_st.deadman_ms = 0;
            ptz_st.active_peer[0] = 0;
            ptz_local_stop(pc);
        }
        if (ptz_st.cal_pid > 0) {
            (void)kill(ptz_st.cal_pid, SIGTERM);
            int reaped = 0;
            for (int w = 0; w < 20; w++) {
                pid_t r = waitpid(ptz_st.cal_pid, NULL, WNOHANG);
                if (r == ptz_st.cal_pid || (r < 0 && errno == ECHILD)) { reaped = 1; break; }
                usleep(50000);
            }
            if (!reaped) {
                (void)kill(ptz_st.cal_pid, SIGKILL);
                while (waitpid(ptz_st.cal_pid, NULL, 0) < 0 && errno == EINTR) {}
            }
            ptz_st.cal_pid = 0;
        }
        ptz_st.cal_active = 0;
        rtsp_pump_close(&pump);
        ws_close_conn(&ws);
        st.connected = 0;
        st.streaming = 0;
        st.active_viewers = 0;
        if (revoked) {
            snprintf(st.state, sizeof st.state, "revoked");
            if (backoff_sec < 30) backoff_sec = 30;
        } else if (mono_ms() - conn_since >= 10000) {
            backoff_sec = 2;
        }
        write_status_file(status_path, &cfg, &st, ptz_avail);
        if (!g_stop && !g_reload) {
            for (int i = 0; i < backoff_sec * 10 && !g_stop && !g_reload; i++) usleep(100000);
            backoff_sec = backoff_sec < 60 ? backoff_sec * 2 : 60;
        }
    }

    if (pid_path && pid_path[0]) unlink(pid_path);
    return 0;
}

/* ------------------------------------------------------------------ CLI entry */
static int print_merged_status(const char *conf_path, const char *status_path,
                               const struct thingino_ptz_cfg *pc) {
    struct fl_config cfg;
    fl_config_load(conf_path, &cfg);
    if (!cfg.label[0]) default_cam_label(pc ? pc->thingino_json : NULL, cfg.label, sizeof cfg.label);

    struct fl_status st;
    memset(&st, 0, sizeof st);
    FILE *f = fopen(status_path, "r");
    if (f) {
        char buf[2048];
        size_t n = fread(buf, 1, sizeof buf - 1, f);
        buf[n] = 0;
        fclose(f);
        st.connected = strstr(buf, "\"connected\":true") != NULL;
        st.streaming = strstr(buf, "\"streaming\":true") != NULL;
        {
            int cl = 0;
            if (json_get_bool(buf, "claimed", &cl) == 0) st.claimed = cl ? 1 : 0;
        }
        (void)json_get_str(buf, "state", st.state, sizeof st.state);
        (void)json_get_str(buf, "pair_code", st.pair_code, sizeof st.pair_code);
        (void)json_get_int(buf, "pair_expires_at", &st.pair_expires_at);
        int64_t av = 0, fr = 0, by = 0;
        if (json_get_int(buf, "active_viewers", &av) == 0) st.active_viewers = (int)av;
        if (json_get_int(buf, "frames_sent", &fr) == 0) st.frames_sent = (uint64_t)fr;
        if (json_get_int(buf, "bytes_sent", &by) == 0) st.bytes_sent = (uint64_t)by;
        (void)json_get_str(buf, "last_error", st.last_error, sizeof st.last_error);
        if (!cfg.cam_id[0]) {
            st.claimed = 0;
            fl_clear_pair_code(&st);
        } else if (st.claimed || (st.pair_expires_at > 0 && (int64_t)time(NULL) > st.pair_expires_at)) {
            fl_clear_pair_code(&st);
        }
        /* Always reconstruct claim_url from validated cfg.server + validated pair_code */
        if (!st.claimed && st.pair_code[0] && valid_pair_code(st.pair_code)) {
            snprintf(st.claim_url, sizeof st.claim_url, "%s/#claim=%s", cfg.server, st.pair_code);
        } else {
            fl_clear_pair_code(&st);
        }
    }
    char out[1536];
    do_format_status_json(&cfg, &st, ptz_is_available(pc), out, sizeof out);
    fputs(out, stdout);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: thingino-fusslink <status|pair|set|unpair|daemon> [options]\n");
        return 2;
    }
    const char *cmd = argv[1];
    const char *conf_path = DEFAULT_CONF_PATH;
    const char *status_path = DEFAULT_STATUS_PATH;
    const char *prudynt_json = DEFAULT_PRUDYNT_JSON;
    const char *pid_path = DEFAULT_PID_PATH;
    const char *rtsp_addr = "";
    const char *ca_file = "";
    const char *opt_server = NULL;
    const char *opt_label = NULL;
    const char *opt_stream = NULL;
    int opt_enabled = -1;
    int drop_uid = -1;

    struct thingino_ptz_cfg ptz_cfg = {
        .motors_bin    = DEFAULT_MOTORS_BIN,
        .presets_bin   = DEFAULT_PRESETS_BIN,
        .set_home_bin  = DEFAULT_SET_HOME_BIN,
        .thingino_json = DEFAULT_THINGINO_JSON,
    };

    struct thingino_udcp_cfg udcp_cfg = {
        .device_class = "lightbulb",
        .platform     = "wyze-bulbcam-t41nq",
        .model        = "Wyze Bulb Cam (T41NQ Thingino)",
        .firmware     = "wyze-bulbcam-thingino v1.0",
        .bulbctl_bin  = DEFAULT_BULBCTL_BIN,
        .reset_bin    = DEFAULT_RESET_BIN,
        .reboot_bin   = DEFAULT_REBOOT_BIN,
        .events_file  = DEFAULT_EVENTS_FILE,
    };
    const char *opt_ctrl_json = NULL;

    for (int i = 2; i < argc; i++) {
        if (!strcmp(argv[i], "--conf") && i + 1 < argc) conf_path = argv[++i];
        else if (!strcmp(argv[i], "--status") && i + 1 < argc) status_path = argv[++i];
        else if (!strcmp(argv[i], "--prudynt-json") && i + 1 < argc) prudynt_json = argv[++i];
        else if (!strcmp(argv[i], "--thingino-json") && i + 1 < argc) ptz_cfg.thingino_json = argv[++i];
        else if (!strcmp(argv[i], "--motors-bin") && i + 1 < argc) ptz_cfg.motors_bin = argv[++i];
        else if (!strcmp(argv[i], "--presets-bin") && i + 1 < argc) ptz_cfg.presets_bin = argv[++i];
        else if (!strcmp(argv[i], "--set-home-bin") && i + 1 < argc) ptz_cfg.set_home_bin = argv[++i];
        else if (!strcmp(argv[i], "--device-class") && i + 1 < argc) udcp_cfg.device_class = argv[++i];
        else if (!strcmp(argv[i], "--platform") && i + 1 < argc) udcp_cfg.platform = argv[++i];
        else if (!strcmp(argv[i], "--model") && i + 1 < argc) udcp_cfg.model = argv[++i];
        else if (!strcmp(argv[i], "--firmware") && i + 1 < argc) udcp_cfg.firmware = argv[++i];
        else if (!strcmp(argv[i], "--bulbctl-bin") && i + 1 < argc) udcp_cfg.bulbctl_bin = argv[++i];
        else if (!strcmp(argv[i], "--reset-bin") && i + 1 < argc) udcp_cfg.reset_bin = argv[++i];
        else if (!strcmp(argv[i], "--reboot-bin") && i + 1 < argc) udcp_cfg.reboot_bin = argv[++i];
        else if (!strcmp(argv[i], "--events-file") && i + 1 < argc) udcp_cfg.events_file = argv[++i];
        else if (!strcmp(argv[i], "--ctrl-json") && i + 1 < argc) opt_ctrl_json = argv[++i];
        else if (!strcmp(argv[i], "--pid") && i + 1 < argc) pid_path = argv[++i];
        else if (!strcmp(argv[i], "--rtsp") && i + 1 < argc) rtsp_addr = argv[++i];
        else if (!strcmp(argv[i], "--ca-file") && i + 1 < argc) ca_file = argv[++i];
        else if (!strcmp(argv[i], "--server") && i + 1 < argc) opt_server = argv[++i];
        else if (!strcmp(argv[i], "--label") && i + 1 < argc) opt_label = argv[++i];
        else if (!strcmp(argv[i], "--stream") && i + 1 < argc) opt_stream = argv[++i];
        else if (!strcmp(argv[i], "--enabled") && i + 1 < argc) opt_enabled = atoi(argv[++i]) ? 1 : 0;
        else if (!strcmp(argv[i], "--uid") && i + 1 < argc) drop_uid = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--allow-custom-server")) g_allow_custom_server = 1;
    }

    udcp_caps_init_preset(&udcp_cfg.caps, udcp_cfg.device_class, udcp_cfg.platform,
                          udcp_cfg.model, udcp_cfg.firmware, ptz_is_available(&ptz_cfg));

    if (!strcmp(cmd, "udcp-caps")) {
        char out[1024];
        if (udcp_format_caps(&udcp_cfg.caps, NULL, out, sizeof out) <= 0) return 1;
        printf("%s\n", out);
        return 0;
    }
    if (!strcmp(cmd, "udcp-state")) {
        char out[1024];
        if (udcp_collect_state_json(&udcp_cfg, out, sizeof out) <= 0) return 1;
        printf("%s\n", out);
        return 0;
    }
    if (!strcmp(cmd, "udcp-ctrl")) {
        if (!opt_ctrl_json || !opt_ctrl_json[0]) {
            fprintf(stderr, "udcp-ctrl requires --ctrl-json '<json>'\n");
            return 2;
        }
        char out[1536];
        if (udcp_dispatch_ctrl(&udcp_cfg, opt_ctrl_json, out, sizeof out, NULL, NULL, 0) <= 0) return 1;
        printf("%s\n", out);
        return 0;
    }

    if (!strcmp(cmd, "status")) {
        return print_merged_status(conf_path, status_path, &ptz_cfg);
    }

    if (!strcmp(cmd, "pair")) {
        struct fl_config cfg;
        struct fl_status st;
        char err[160] = "";
        if (do_pair_register(conf_path, status_path, &ptz_cfg, ca_file, opt_server, opt_label,
                             &cfg, &st, err, sizeof err) != 0) {
            char eesc[200];
            json_escape(err, eesc, sizeof eesc);
            printf("{\"ok\":false,\"error\":\"%s\"}\n", eesc);
            return 1;
        }
        signal_daemon_reload(pid_path);
        char out[1536];
        do_format_status_json(&cfg, &st, ptz_is_available(&ptz_cfg), out, sizeof out);
        fputs(out, stdout);
        return 0;
    }

    if (!strcmp(cmd, "set")) {
        struct fl_config cfg;
        fl_config_load(conf_path, &cfg);
        if (opt_enabled >= 0) cfg.enabled = opt_enabled;
        if (opt_stream) {
            if (strcmp(opt_stream, "sd") != 0 && strcmp(opt_stream, "hd") != 0) {
                printf("{\"ok\":false,\"error\":\"stream must be sd or hd\"}\n");
                return 1;
            }
            snprintf(cfg.stream, sizeof cfg.stream, "%s", opt_stream);
        }
        if (opt_server && opt_server[0]) {
            int tl = 0, pt = 0;
            char h[128], bp[96];
            if (parse_url(opt_server, &tl, h, sizeof h, &pt, bp, sizeof bp) != 0) {
                printf("{\"ok\":false,\"error\":\"server must be a valid https:// URL\"}\n");
                return 1;
            }
            snprintf(cfg.server, sizeof cfg.server, "%s", opt_server);
        }
        if (opt_label) sanitize_label(opt_label, cfg.label, sizeof cfg.label);
        if (fl_config_save(conf_path, &cfg) != 0) {
            printf("{\"ok\":false,\"error\":\"failed saving fusslink.conf\"}\n");
            return 1;
        }
        signal_daemon_reload(pid_path);
        return print_merged_status(conf_path, status_path, &ptz_cfg);
    }

    if (!strcmp(cmd, "unpair")) {
        struct fl_config cfg;
        fl_config_load(conf_path, &cfg);
        cfg.enabled = 0;
        cfg.cam_id[0] = 0;
        cfg.device_secret[0] = 0;
        if (fl_config_save(conf_path, &cfg) != 0) {
            printf("{\"ok\":false,\"error\":\"failed saving fusslink.conf\"}\n");
            return 1;
        }
        struct fl_status st;
        memset(&st, 0, sizeof st);
        snprintf(st.state, sizeof st.state, "unpaired");
        write_status_file(status_path, &cfg, &st, ptz_is_available(&ptz_cfg));
        signal_daemon_reload(pid_path);
        char out[1536];
        do_format_status_json(&cfg, &st, ptz_is_available(&ptz_cfg), out, sizeof out);
        fputs(out, stdout);
        return 0;
    }

    if (!strcmp(cmd, "daemon")) {
        return run_daemon(conf_path, status_path, prudynt_json, &ptz_cfg, &udcp_cfg, rtsp_addr, ca_file, pid_path, drop_uid);
    }

    fprintf(stderr, "unknown subcommand: %s\n", cmd);
    return 2;
}
