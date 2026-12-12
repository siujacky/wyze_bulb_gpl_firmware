/* SPDX-License-Identifier: MIT
 * wyze-bulb-ctl.c - Zero-shell C99 hardware controller for Wyze Bulb Cam (Ingenic T41NQ).
 *
 * Follows verified stock Wyze Bulb Cam (appver 21.1.6.1117) hardware pinout:
 *   - E26 White Bulb LED: T41 hardware PWM1 (PC16 / GPIO 80) + enable GPIO 79 (PC15)
 *                         (runtime configurable to pwm / gpio / ttyS2 in /etc/thingino.json)
 *   - IR 850nm LED:       GPIO 81 (PC17 / PWM2)
 *   - IR-Cut H-Bridge:    GPIO 50 (PB18) & GPIO 49 (PB17) (100ms pulse, then release low)
 *   - Status LEDs:        GPIO 38 (PB6, blue) & GPIO 39 (PB7, red/yellow)
 *   - Speaker PA Enable:  GPIO 63 (PB31)
 *   - Reset Button:       GPIO 62 (PB30)
 *   - MicroSD CD / PWR:   GPIO 57 (PB25) / GPIO 61 (PB29)
 *   - WLAN Reset:         GPIO 72 (PC8)
 *
 * Security invariants:
 *   - Zero system() / popen() calls; uses direct sysfs/dev/termios I/O and fork/execv.
 *   - Bounded parameters (brightness 1..100, siren duration 1..60s, validated GPIO 0..127).
 *   - Supports WYZE_BULB_ROOT environment override for offline host/QEMU testing.
 */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#define MAX_PATH_LEN 256

struct bulb_cfg {
    char backend[16];     /* "pwm" | "gpio" | "ttyS2" */
    int  pwm_channel;     /* default 1 (PC16 / GPIO 80) */
    int  pwm_gpio;        /* default 80 */
    int  pwm_period_ns;   /* default 1000000 (1 kHz) */
    int  enable_gpio;     /* default 79 (PC15) */
    int  ir_gpio;         /* default 81 (PC17) */
    int  ircut_a;         /* default 50 (PB18) */
    int  ircut_b;         /* default 49 (PB17) */
    int  led_blue;        /* default 38 (PB6) */
    int  led_red;         /* default 39 (PB7) */
    int  spk_en;          /* default 63 (PB31) */
    char uart_dev[64];    /* default "/dev/ttyS2" */
};

struct bulb_state {
    int  floodlight;      /* 0 or 1 */
    int  brightness;      /* 1..100 */
    char ir_mode[12];     /* "auto" | "on" | "off" */
    char front_led[12];   /* "auto" | "on" | "off" */
    int  siren;           /* 0 or 1 */
    int  siren_until;     /* epoch sec, 0 if off */
};

static const char *root_prefix(void) {
    const char *r = getenv("WYZE_BULB_ROOT");
    return (r && r[0]) ? r : "";
}

static void join_root(char *out, size_t sz, const char *abs_path) {
    const char *r = root_prefix();
    if (r[0]) {
        snprintf(out, sz, "%s%s", r, abs_path);
    } else {
        snprintf(out, sz, "%s", abs_path);
    }
}

static void mkdir_p_dir(const char *path) {
    char tmp[MAX_PATH_LEN];
    snprintf(tmp, sizeof(tmp), "%s", path);
    for (char *p = tmp + 1; *p; p++) {
        if (*p == '/') {
            *p = '\0';
            (void)mkdir(tmp, 0755);
            *p = '/';
        }
    }
    (void)mkdir(tmp, 0755);
}

static int write_text_file(const char *path, const char *val) {
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) {
        fd = open(path, O_WRONLY);
        if (fd < 0) return -1;
    }
    size_t len = strlen(val);
    ssize_t w = write(fd, val, len);
    close(fd);
    return (w == (ssize_t)len) ? 0 : -1;
}

static int write_sysfs(const char *rel_abs, const char *val) {
    char path[MAX_PATH_LEN];
    join_root(path, sizeof(path), rel_abs);
    /* In mock-root mode, ensure parent dir exists so tests can assert writes cleanly. */
    if (root_prefix()[0]) {
        char dir[MAX_PATH_LEN];
        snprintf(dir, sizeof(dir), "%s", path);
        char *slash = strrchr(dir, '/');
        if (slash) {
            *slash = '\0';
            mkdir_p_dir(dir);
        }
        return write_text_file(path, val);
    }
    int fd = open(path, O_WRONLY);
    if (fd < 0) return -1;
    size_t len = strlen(val);
    ssize_t w = write(fd, val, len);
    close(fd);
    return (w == (ssize_t)len) ? 0 : -1;
}

static int read_text_file(const char *path, char *buf, size_t sz) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) return -1;
    ssize_t n = read(fd, buf, sz - 1);
    close(fd);
    if (n < 0) return -1;
    buf[n] = '\0';
    return (int)n;
}

/* Minimal, safe JSON key extraction (flat/section lookup without heap alloc) */
static int json_find_int(const char *json, const char *key, int defval) {
    char pat[64];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = strstr(json, pat);
    if (!p) return defval;
    p = strchr(p + strlen(pat), ':');
    if (!p) return defval;
    p++;
    while (*p && isspace((unsigned char)*p)) p++;
    if (*p != '-' && !isdigit((unsigned char)*p)) return defval;
    return (int)strtol(p, NULL, 10);
}

static int json_find_bool(const char *json, const char *key, int defval) {
    char pat[64];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = strstr(json, pat);
    if (!p) return defval;
    p = strchr(p + strlen(pat), ':');
    if (!p) return defval;
    p++;
    while (*p && isspace((unsigned char)*p)) p++;
    if (strncmp(p, "true", 4) == 0 || *p == '1') return 1;
    if (strncmp(p, "false", 5) == 0 || *p == '0') return 0;
    return defval;
}

static void json_find_str(const char *json, const char *key, char *out, size_t outsz, const char *defval) {
    char pat[64];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = strstr(json, pat);
    if (!p) {
        snprintf(out, outsz, "%s", defval);
        return;
    }
    p = strchr(p + strlen(pat), ':');
    if (!p) {
        snprintf(out, outsz, "%s", defval);
        return;
    }
    p++;
    while (*p && isspace((unsigned char)*p)) p++;
    if (*p != '"') {
        snprintf(out, outsz, "%s", defval);
        return;
    }
    p++;
    size_t i = 0;
    while (*p && *p != '"' && i + 1 < outsz) {
        if (*p == '\\' && p[1]) p++;
        out[i++] = *p++;
    }
    out[i] = '\0';
}

static void load_cfg(struct bulb_cfg *c) {
    memset(c, 0, sizeof(*c));
    snprintf(c->backend, sizeof(c->backend), "pwm");
    c->pwm_channel   = 1;
    c->pwm_gpio      = 80;
    c->pwm_period_ns = 1000000;
    c->enable_gpio   = 79;
    c->ir_gpio       = 81;
    c->ircut_a       = 50;
    c->ircut_b       = 49;
    c->led_blue      = 38;
    c->led_red       = 39;
    c->spk_en        = 63;
    snprintf(c->uart_dev, sizeof(c->uart_dev), "/dev/ttyS2");

    char path[MAX_PATH_LEN];
    char buf[16384];
    join_root(path, sizeof(path), "/etc/thingino.json");
    if (read_text_file(path, buf, sizeof(buf)) <= 0) return;

    const char *sect = strstr(buf, "\"bulb\"");
    if (!sect) return;

    json_find_str(sect, "backend", c->backend, sizeof(c->backend), "pwm");
    if (strcmp(c->backend, "pwm") != 0 && strcmp(c->backend, "gpio") != 0 && strcmp(c->backend, "ttyS2") != 0) {
        snprintf(c->backend, sizeof(c->backend), "pwm");
    }
    int ch = json_find_int(sect, "pwm_channel", 1);
    if (ch >= 0 && ch <= 7) c->pwm_channel = ch;
    int pg = json_find_int(sect, "pwm_gpio", 80);
    if (pg >= 0 && pg <= 127) c->pwm_gpio = pg;
    int per = json_find_int(sect, "pwm_period_ns", 1000000);
    if (per >= 10000 && per <= 10000000) c->pwm_period_ns = per;
    int eg = json_find_int(sect, "enable_gpio", 79);
    if (eg >= -1 && eg <= 127) c->enable_gpio = eg;
    int ir = json_find_int(sect, "ir_gpio", 81);
    if (ir >= 0 && ir <= 127) c->ir_gpio = ir;
    int lb = json_find_int(sect, "led_blue_gpio", 38);
    if (lb >= 0 && lb <= 127) c->led_blue = lb;
    int lr = json_find_int(sect, "led_red_gpio", 39);
    if (lr >= 0 && lr <= 127) c->led_red = lr;
    int spk = json_find_int(sect, "spk_en_gpio", 63);
    if (spk >= 0 && spk <= 127) c->spk_en = spk;
    json_find_str(sect, "uart_dev", c->uart_dev, sizeof(c->uart_dev), "/dev/ttyS2");
    if (strncmp(c->uart_dev, "/dev/tty", 8) != 0) {
        snprintf(c->uart_dev, sizeof(c->uart_dev), "/dev/ttyS2");
    }
}

static void load_state(struct bulb_state *st) {
    memset(st, 0, sizeof(*st));
    st->floodlight = 0;
    st->brightness = 100;
    snprintf(st->ir_mode, sizeof(st->ir_mode), "auto");
    snprintf(st->front_led, sizeof(st->front_led), "auto");
    st->siren = 0;
    st->siren_until = 0;

    char path[MAX_PATH_LEN];
    char buf[1024];
    join_root(path, sizeof(path), "/run/wyze-bulb/state.json");
    if (read_text_file(path, buf, sizeof(buf)) > 0) {
        st->floodlight = json_find_bool(buf, "floodlight", 0);
        st->brightness = json_find_int(buf, "brightness", 100);
        if (st->brightness < 1) st->brightness = 1;
        if (st->brightness > 100) st->brightness = 100;
        json_find_str(buf, "ir_mode", st->ir_mode, sizeof(st->ir_mode), "auto");
        json_find_str(buf, "front_led", st->front_led, sizeof(st->front_led), "auto");
        st->siren = json_find_bool(buf, "siren", 0);
        st->siren_until = json_find_int(buf, "siren_until", 0);
        if (st->siren && st->siren_until > 0 && time(NULL) >= (time_t)st->siren_until) {
            st->siren = 0;
            st->siren_until = 0;
        }
    }
}

static void save_state(const struct bulb_state *st) {
    char dir[MAX_PATH_LEN], tmp[MAX_PATH_LEN + 32], path[MAX_PATH_LEN + 32];
    char json[512];
    join_root(dir, sizeof(dir), "/run/wyze-bulb");
    mkdir_p_dir(dir);
    snprintf(tmp, sizeof(tmp), "%s/state.json.tmp", dir);
    snprintf(path, sizeof(path), "%s/state.json", dir);
    snprintf(json, sizeof(json),
        "{\"floodlight\":%s,\"brightness\":%d,\"ir_mode\":\"%s\",\"front_led\":\"%s\",\"siren\":%s,\"siren_until\":%d}\n",
        st->floodlight ? "true" : "false",
        st->brightness,
        st->ir_mode,
        st->front_led,
        st->siren ? "true" : "false",
        st->siren_until);
    if (write_text_file(tmp, json) == 0) {
        (void)rename(tmp, path);
    }
}

static int gpio_set(int pin, int val) {
    if (pin < 0 || pin > 127) return -1;
    char num[16], pdir[96], pval[96];
    snprintf(num, sizeof(num), "%d", pin);
    (void)write_sysfs("/sys/class/gpio/export", num);
    snprintf(pdir, sizeof(pdir), "/sys/class/gpio/gpio%d/direction", pin);
    snprintf(pval, sizeof(pval), "/sys/class/gpio/gpio%d/value", pin);
    /* Use atomic sysfs direction ("high"/"low") to avoid LOW glitch before setting HIGH */
    if (write_sysfs(pdir, val ? "high" : "low") == 0) {
        if (root_prefix()[0]) {
            (void)write_sysfs(pval, val ? "1" : "0");
        }
        return 0;
    }
    (void)write_sysfs(pdir, "out");
    return write_sysfs(pval, val ? "1" : "0");
}

/* Prefer kernel gpio-leds sysfs (/sys/class/leds/led_*) when registered in DTB,
 * falling back to raw sysfs GPIO when leds-gpio does not own the pin (e.g. mock-root tests). */
static int led_set(const char *led_name, int fallback_gpio, int on) {
    char p_bright[128], p_trig[128], abs_bright[MAX_PATH_LEN];
    snprintf(p_bright, sizeof(p_bright), "/sys/class/leds/%s/brightness", led_name);
    join_root(abs_bright, sizeof(abs_bright), p_bright);
    if (access(abs_bright, W_OK) == 0) {
        snprintf(p_trig, sizeof(p_trig), "/sys/class/leds/%s/trigger", led_name);
        (void)write_sysfs(p_trig, "none");
        return write_sysfs(p_bright, on ? "1" : "0");
    }
    return gpio_set(fallback_gpio, on);
}

static int exec_fixed(const char *bin, char *const argv[]) {
    if (root_prefix()[0]) return 0; /* Do not execute host binaries under mock-root tests */
    if (access(bin, X_OK) != 0) return -1;
    pid_t pid = fork();
    if (pid < 0) return -1;
    if (pid == 0) {
        int devnull = open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            dup2(devnull, 0);
            dup2(devnull, 1);
            dup2(devnull, 2);
            if (devnull > 2) close(devnull);
        }
        execv(bin, argv);
        _exit(127);
    }
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    return (WIFEXITED(status) && WEXITSTATUS(status) == 0) ? 0 : -1;
}

static int apply_pwm(const struct bulb_cfg *c, int on, int brightness) {
    int duty = 0;
    if (on) {
        if (brightness < 1) brightness = 1;
        if (brightness > 100) brightness = 100;
        duty = (int)(((int64_t)c->pwm_period_ns * brightness) / 100);
    }
    char ch_s[16], per_s[32], duty_s[32], p_per[128], p_duty[128], p_en[128];
    snprintf(ch_s, sizeof(ch_s), "%d", c->pwm_channel);
    snprintf(per_s, sizeof(per_s), "%d", c->pwm_period_ns);
    snprintf(duty_s, sizeof(duty_s), "%d", duty);

    (void)write_sysfs("/sys/class/pwm/pwmchip0/export", ch_s);
    snprintf(p_per, sizeof(p_per), "/sys/class/pwm/pwmchip0/pwm%d/period", c->pwm_channel);
    snprintf(p_duty, sizeof(p_duty), "/sys/class/pwm/pwmchip0/pwm%d/duty_cycle", c->pwm_channel);
    snprintf(p_en, sizeof(p_en), "/sys/class/pwm/pwmchip0/pwm%d/enable", c->pwm_channel);

    int rc = write_sysfs(p_per, per_s);
    (void)write_sysfs(p_duty, duty_s);
    (void)write_sysfs(p_en, on ? "1" : "0");

    /* Also invoke Thingino /usr/sbin/pwm if sysfs PWM is absent on real hardware */
    if (rc != 0 && !root_prefix()[0]) {
        char *argv_on[]  = { "pwm", "-c", ch_s, "-e", "-p", "1", "-P", per_s, "-D", duty_s, NULL };
        char *argv_off[] = { "pwm", "-c", ch_s, "-d", NULL };
        (void)exec_fixed("/usr/sbin/pwm", on ? argv_on : argv_off);
    }

    if (c->enable_gpio >= 0) {
        (void)gpio_set(c->enable_gpio, on ? 1 : 0);
    }
    return 0;
}

static int apply_uart_bulb(const struct bulb_cfg *c, int on, int brightness) {
    char dev[MAX_PATH_LEN];
    join_root(dev, sizeof(dev), c->uart_dev);
    int fd = open(dev, O_RDWR | O_NOCTTY | O_NONBLOCK);
    if (fd < 0) return -1;
    struct termios tio;
    if (tcgetattr(fd, &tio) == 0) {
        cfmakeraw(&tio);
        cfsetispeed(&tio, B9600);
        cfsetospeed(&tio, B9600);
        (void)tcsetattr(fd, TCSANOW, &tio);
    }
    /* Standard compact 6-byte framed brightness packet (header 0xAA 0x55, cmd 0x01, on, pct, xor) */
    uint8_t pct = (uint8_t)(on ? brightness : 0);
    uint8_t pkt[6] = { 0xAA, 0x55, 0x01, (uint8_t)(on ? 1 : 0), pct, 0 };
    pkt[5] = (uint8_t)(pkt[2] ^ pkt[3] ^ pkt[4]);
    ssize_t w = write(fd, pkt, sizeof(pkt));
    close(fd);
    return (w == (ssize_t)sizeof(pkt)) ? 0 : -1;
}

static int cmd_floodlight(const struct bulb_cfg *c, struct bulb_state *st, int on, int has_bright, int bright) {
    if (has_bright) {
        if (bright < 1 || bright > 100) {
            fprintf(stderr, "brightness must be 1..100\n");
            return 1;
        }
        st->brightness = bright;
    }
    st->floodlight = on ? 1 : 0;
    if (strcmp(c->backend, "gpio") == 0) {
        (void)gpio_set(c->enable_gpio >= 0 ? c->enable_gpio : c->pwm_gpio, st->floodlight);
    } else if (strcmp(c->backend, "ttyS2") == 0) {
        (void)apply_uart_bulb(c, st->floodlight, st->brightness);
    } else {
        (void)apply_pwm(c, st->floodlight, st->brightness);
    }
    save_state(st);
    return 0;
}

static void notify_daynightd(const char *force_mode) {
    if (root_prefix()[0]) return;
    char *argv_jct[] = { "jct", "/etc/thingino.json", "set", "daynight.force_mode", (char *)force_mode, NULL };
    (void)exec_fixed("/usr/bin/jct", argv_jct);
    char buf[32];
    if (read_text_file("/run/daynightd.pid", buf, sizeof(buf)) > 0) {
        pid_t pid = (pid_t)strtol(buf, NULL, 10);
        if (pid > 1) (void)kill(pid, SIGHUP);
    }
}

static int cmd_ir(const struct bulb_cfg *c, struct bulb_state *st, const char *mode) {
    if (!mode || (strcmp(mode, "auto") != 0 && strcmp(mode, "on") != 0 && strcmp(mode, "off") != 0)) {
        fprintf(stderr, "ir mode must be auto|on|off\n");
        return 1;
    }
    snprintf(st->ir_mode, sizeof(st->ir_mode), "%s", mode);
    if (strcmp(mode, "on") == 0) {
        (void)gpio_set(c->ir_gpio, 1);
        /* Pulse IR-cut coil to night position (GPIO 50) then release low */
        (void)gpio_set(c->ircut_b, 0);
        (void)gpio_set(c->ircut_a, 1);
        if (!root_prefix()[0]) usleep(100000);
        (void)gpio_set(c->ircut_a, 0);
        notify_daynightd("night");
        char *argv[] = { "daynight", "night", NULL };
        (void)exec_fixed("/usr/sbin/daynight", argv);
    } else if (strcmp(mode, "off") == 0) {
        (void)gpio_set(c->ir_gpio, 0);
        /* Pulse IR-cut coil to day position (GPIO 49) then release low */
        (void)gpio_set(c->ircut_a, 0);
        (void)gpio_set(c->ircut_b, 1);
        if (!root_prefix()[0]) usleep(100000);
        (void)gpio_set(c->ircut_b, 0);
        notify_daynightd("day");
        char *argv[] = { "daynight", "day", NULL };
        (void)exec_fixed("/usr/sbin/daynight", argv);
    } else {
        /* Auto mode clears force_mode and signals daynightd to resume photosensing */
        notify_daynightd("");
    }
    save_state(st);
    return 0;
}

static int cmd_led(const struct bulb_cfg *c, struct bulb_state *st, const char *mode) {
    if (!mode || (strcmp(mode, "auto") != 0 && strcmp(mode, "on") != 0 && strcmp(mode, "off") != 0)) {
        fprintf(stderr, "led mode must be auto|on|off\n");
        return 1;
    }
    snprintf(st->front_led, sizeof(st->front_led), "%s", mode);
    if (strcmp(mode, "off") == 0) {
        (void)led_set("led_b", c->led_blue, 0);
        (void)led_set("led_r", c->led_red, 0);
    } else {
        (void)led_set("led_b", c->led_blue, 1);
        (void)led_set("led_r", c->led_red, 0);
    }
    save_state(st);
    return 0;
}

static void stop_siren_pid(void) {
    char path[MAX_PATH_LEN], buf[32];
    join_root(path, sizeof(path), "/run/wyze-bulb/siren.pid");
    if (read_text_file(path, buf, sizeof(buf)) > 0) {
        pid_t pid = (pid_t)strtol(buf, NULL, 10);
        if (pid > 1) (void)kill(pid, SIGTERM);
    }
    (void)unlink(path);
}

static int cmd_siren(const struct bulb_cfg *c, struct bulb_state *st, int on, int duration_sec) {
    stop_siren_pid();
    if (!on) {
        (void)gpio_set(c->spk_en, 0);
        st->siren = 0;
        st->siren_until = 0;
        save_state(st);
        return 0;
    }
    if (duration_sec < 1) duration_sec = 15;
    if (duration_sec > 60) duration_sec = 60;
    (void)gpio_set(c->spk_en, 1);
    st->siren = 1;
    st->siren_until = (int)time(NULL) + duration_sec;
    save_state(st);

    /* On real target (non-mock), spawn bounded alarm audio helper that auto-stops PA */
    if (!root_prefix()[0]) {
        pid_t pid = fork();
        if (pid == 0) {
            (void)setsid();
            char pidp[MAX_PATH_LEN], pids[24];
            join_root(pidp, sizeof(pidp), "/run/wyze-bulb/siren.pid");
            snprintf(pids, sizeof(pids), "%d\n", (int)getpid());
            (void)write_text_file(pidp, pids);

            int dsp = open("/dev/dsp", O_WRONLY);
            if (dsp >= 0) {
                /* Synthesize clean alternating 1600 Hz / 2200 Hz 8 kHz 16-bit PCM tone */
                int16_t chunk[800]; /* 100 ms */
                int total_chunks = duration_sec * 10;
                for (int k = 0; k < total_chunks; k++) {
                    int period = (k % 4 < 2) ? 5 : 4; /* ~1600 Hz / 2000 Hz */
                    for (int i = 0; i < 800; i++) {
                        chunk[i] = ((i % period) < (period / 2)) ? 14000 : -14000;
                    }
                    if (write(dsp, chunk, sizeof(chunk)) <= 0) break;
                }
                close(dsp);
            } else {
                sleep((unsigned int)duration_sec);
            }
            (void)gpio_set(c->spk_en, 0);
            struct bulb_state end_st;
            load_state(&end_st);
            end_st.siren = 0;
            end_st.siren_until = 0;
            save_state(&end_st);
            (void)unlink(pidp);
            _exit(0);
        }
    }
    return 0;
}

static int read_wifi_rssi(int *has_rssi) {
    *has_rssi = 0;
    char path[MAX_PATH_LEN], buf[2048];
    join_root(path, sizeof(path), "/proc/net/wireless");
    if (read_text_file(path, buf, sizeof(buf)) > 0) {
        char *line = buf;
        while (line && *line) {
            char *nl = strchr(line, '\n');
            if (nl) *nl = '\0';
            char *colon = strchr(line, ':');
            if (colon && strstr(line, "wlan")) {
                double link = 0, level = 0;
                int status = 0;
                if (sscanf(colon + 1, "%d %lf %lf", &status, &link, &level) == 3) {
                    int rssi = (int)level;
                    if (rssi > 0 && rssi <= 255) rssi -= 256;
                    if (rssi >= -120 && rssi <= 0) {
                        *has_rssi = 1;
                        return rssi;
                    }
                }
            }
            line = nl ? nl + 1 : NULL;
        }
    }
    /* Fallback for cfg80211 drivers (like ATBM6062S) where /proc/net/wireless is empty:
     * invoke wpa_cli signal_poll via direct fork/execv pipe (zero shell). */
    if (!root_prefix()[0] && access("/run/wpa_supplicant/wlan0", F_OK) == 0 && access("/usr/sbin/wpa_cli", X_OK) == 0) {
        int pfd[2];
        if (pipe(pfd) == 0) {
            pid_t pid = fork();
            if (pid == 0) {
                dup2(pfd[1], 1);
                int dn = open("/dev/null", O_RDWR);
                if (dn >= 0) { dup2(dn, 0); dup2(dn, 2); if (dn > 2) close(dn); }
                close(pfd[0]);
                close(pfd[1]);
                char *argv[] = { "wpa_cli", "-p", "/run/wpa_supplicant", "-i", "wlan0", "signal_poll", NULL };
                execv("/usr/sbin/wpa_cli", argv);
                _exit(127);
            }
            close(pfd[1]);
            if (pid > 0) {
                char out[512];
                ssize_t n = read(pfd[0], out, sizeof(out) - 1);
                close(pfd[0]);
                int st = 0;
                while (waitpid(pid, &st, 0) < 0 && errno == EINTR) {}
                if (n > 0) {
                    out[n] = '\0';
                    const char *rp = strstr(out, "RSSI=");
                    if (rp) {
                        int rssi = (int)strtol(rp + 5, NULL, 10);
                        if (rssi >= -120 && rssi <= -1) {
                            *has_rssi = 1;
                            return rssi;
                        }
                    }
                }
            } else {
                close(pfd[0]);
            }
        }
    }
    return 0;
}

static int64_t read_uptime_sec(void) {
    char buf[128];
    if (read_text_file("/proc/uptime", buf, sizeof(buf)) > 0) {
        return (int64_t)strtod(buf, NULL);
    }
    return 0;
}

static int read_storage_pct(int *has_storage) {
    *has_storage = 0;
    struct statvfs vfs;
    const char *mnt = root_prefix()[0] ? root_prefix() : "/mnt/mmcblk0p1";
    if (statvfs(mnt, &vfs) == 0 && vfs.f_blocks > 0) {
        unsigned long long used = vfs.f_blocks - vfs.f_bfree;
        int pct = (int)((used * 100ULL) / vfs.f_blocks);
        if (pct < 0) pct = 0;
        if (pct > 100) pct = 100;
        *has_storage = 1;
        return pct;
    }
    return 0;
}

static void print_status(const struct bulb_cfg *c, const struct bulb_state *st) {
    int has_rssi = 0, has_storage = 0;
    int rssi = read_wifi_rssi(&has_rssi);
    int spct = read_storage_pct(&has_storage);
    int64_t up = read_uptime_sec();
    printf("{\"ok\":true,\"device_class\":\"lightbulb\",\"platform\":\"wyze-bulbcam-t41nq\","
           "\"backend\":\"%s\",\"pwm_channel\":%d,\"pwm_gpio\":%d,\"enable_gpio\":%d,"
           "\"floodlight\":%s,\"brightness\":%d,\"ir_mode\":\"%s\",\"front_led\":\"%s\","
           "\"siren\":%s,\"uptime_sec\":%lld",
           c->backend, c->pwm_channel, c->pwm_gpio, c->enable_gpio,
           st->floodlight ? "true" : "false", st->brightness, st->ir_mode, st->front_led,
           st->siren ? "true" : "false", (long long)up);
    if (has_rssi) printf(",\"wifi_rssi\":%d", rssi);
    else          printf(",\"wifi_rssi\":null");
    if (has_storage) printf(",\"storage_pct\":%d", spct);
    else             printf(",\"storage_pct\":null");
    printf("}\n");
}

static void print_probe(const struct bulb_cfg *c, const struct bulb_state *st) {
    printf("{\"ok\":true,\"soc\":\"Ingenic T41NQ (XBurst2 MIPS32le)\",\"sensor\":\"GC3003A (i2c0@0x37)\","
           "\"wifi\":\"AltoBeam ATBM6062S (SDIO msc1)\",\"flash\":\"ZB25VQ128 16 MiB SPI NOR\","
           "\"gpio\":{\"led_blue\":%d,\"led_red\":%d,\"ir850\":%d,\"ircut\":[%d,%d],"
           "\"spk_en\":%d,\"bulb_pwm_gpio\":%d,\"bulb_pwm_ch\":%d,\"bulb_en_gpio\":%d,"
           "\"mmc_cd\":57,\"mmc_power\":61,\"reset_btn\":62,\"wlan_rst\":72},"
           "\"backend\":\"%s\",\"floodlight\":%s,\"brightness\":%d,\"ir_mode\":\"%s\","
           "\"front_led\":\"%s\",\"siren\":%s}\n",
           c->led_blue, c->led_red, c->ir_gpio, c->ircut_b, c->ircut_a,
           c->spk_en, c->pwm_gpio, c->pwm_channel, c->enable_gpio,
           c->backend, st->floodlight ? "true" : "false", st->brightness,
           st->ir_mode, st->front_led, st->siren ? "true" : "false");
}

static void usage(void) {
    fprintf(stderr,
        "Usage: wyze-bulb-ctl <command> [args]\n"
        "  init                                       Initialize safe boot defaults\n"
        "  status                                     Print JSON lighting & telemetry state\n"
        "  probe                                      Print JSON hardware pin/device map\n"
        "  floodlight <on|off> [--brightness 1..100]  Control E26 white LED bulb\n"
        "  ir <auto|on|off>                           Control IR 850nm LED + IR-cut\n"
        "  led <auto|on|off>                          Control status LEDs (GPIO 38/39)\n"
        "  siren <on|off> [--duration 1..60]          Control speaker siren (GPIO 63 PA)\n");
}

int main(int argc, char **argv) {
    if (argc < 2) {
        usage();
        return 2;
    }
    struct bulb_cfg cfg;
    struct bulb_state st;
    load_cfg(&cfg);
    load_state(&st);

    const char *cmd = argv[1];
    if (strcmp(cmd, "init") == 0) {
        (void)gpio_set(cfg.spk_en, 0);
        (void)led_set("led_b", cfg.led_blue, 1);
        (void)led_set("led_r", cfg.led_red, 0);
        /* Ensure IR LED is off and IR-cut is closed (DAY, GPIO 49) at startup unless night mode is already active */
        char dn_path[MAX_PATH_LEN], dn_mode[32];
        join_root(dn_path, sizeof(dn_path), "/run/thingino/daynight_mode");
        int is_night = (read_text_file(dn_path, dn_mode, sizeof(dn_mode)) > 0 && strncmp(dn_mode, "night", 5) == 0);
        if (!is_night) {
            (void)gpio_set(cfg.ir_gpio, 0);
            (void)gpio_set(cfg.ircut_a, 0);
            (void)gpio_set(cfg.ircut_b, 1);
            if (!root_prefix()[0]) usleep(100000);
            (void)gpio_set(cfg.ircut_b, 0);
        }
        save_state(&st);
        print_status(&cfg, &st);
        return 0;
    }
    if (strcmp(cmd, "status") == 0) {
        print_status(&cfg, &st);
        return 0;
    }
    if (strcmp(cmd, "probe") == 0) {
        print_probe(&cfg, &st);
        return 0;
    }
    if (strcmp(cmd, "floodlight") == 0 && argc >= 3) {
        int on = (strcmp(argv[2], "on") == 0 || strcmp(argv[2], "1") == 0);
        if (!on && strcmp(argv[2], "off") != 0 && strcmp(argv[2], "0") != 0) {
            usage();
            return 2;
        }
        int has_b = 0, bright = st.brightness;
        for (int i = 3; i + 1 < argc; i++) {
            if (strcmp(argv[i], "--brightness") == 0) {
                has_b = 1;
                bright = (int)strtol(argv[++i], NULL, 10);
            }
        }
        if (cmd_floodlight(&cfg, &st, on, has_b, bright) != 0) return 1;
        print_status(&cfg, &st);
        return 0;
    }
    if (strcmp(cmd, "ir") == 0 && argc >= 3) {
        if (cmd_ir(&cfg, &st, argv[2]) != 0) return 1;
        print_status(&cfg, &st);
        return 0;
    }
    if (strcmp(cmd, "led") == 0 && argc >= 3) {
        if (cmd_led(&cfg, &st, argv[2]) != 0) return 1;
        print_status(&cfg, &st);
        return 0;
    }
    if (strcmp(cmd, "siren") == 0 && argc >= 3) {
        int on = (strcmp(argv[2], "on") == 0 || strcmp(argv[2], "1") == 0);
        if (!on && strcmp(argv[2], "off") != 0 && strcmp(argv[2], "0") != 0) {
            usage();
            return 2;
        }
        int dur = 15;
        for (int i = 3; i + 1 < argc; i++) {
            if (strcmp(argv[i], "--duration") == 0) {
                dur = (int)strtol(argv[++i], NULL, 10);
            }
        }
        if (cmd_siren(&cfg, &st, on, dur) != 0) return 1;
        print_status(&cfg, &st);
        return 0;
    }

    usage();
    return 2;
}
