/* SPDX-License-Identifier: MIT
 * cctv_udcp.c - Zero-allocation C99 implementation of UDCP v1.
 */
#include "cctv_udcp.h"

#include <ctype.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Minimal safe depth-aware JSON key finder (no malloc, bounded to enclosing '{...}' at depth 1).
 * Prevents nested-object key shadowing (e.g. client-controlled params.scope overriding top-level scope)
 * and prevents sub-object lookups from leaking into outer JSON keys. */
static const char *find_json_key(const char *json, const char *key) {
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

static int extract_json_str(const char *json, const char *key, char *out, size_t outsz) {
    if (!out || outsz == 0) return -1;
    out[0] = '\0';
    const char *v = find_json_key(json, key);
    if (!v || *v != '"') return -1;
    v++;
    size_t i = 0;
    while (*v && *v != '"') {
        char c = *v++;
        if (c == '\\') {
            if (!*v) return -1;
            char esc = *v++;
            switch (esc) {
                case '"':  c = '"'; break;
                case '\\': c = '\\'; break;
                case '/':  c = '/'; break;
                case 'n':  c = '\n'; break;
                case 'r':  c = '\r'; break;
                case 't':  c = '\t'; break;
                default:   c = esc; break;
            }
        }
        if (i + 1 < outsz) out[i++] = c;
    }
    if (*v != '"') return -1;
    out[i] = '\0';
    return 0;
}

static int extract_json_bool(const char *json, const char *key, int *val_out) {
    const char *v = find_json_key(json, key);
    if (!v) return -1;
    if (strncmp(v, "true", 4) == 0 && !isalnum((unsigned char)v[4])) {
        *val_out = 1;
        return 0;
    }
    if (strncmp(v, "false", 5) == 0 && !isalnum((unsigned char)v[5])) {
        *val_out = 0;
        return 0;
    }
    return -1;
}

static int extract_json_int(const char *json, const char *key, int *val_out) {
    const char *v = find_json_key(json, key);
    if (!v) return -1;
    if (*v != '-' && !isdigit((unsigned char)*v)) return -1;
    char *end = NULL;
    long n = strtol(v, &end, 10);
    if (!end || end == v) return -1;
    *val_out = (int)n;
    return 0;
}

const char *udcp_valid_device_class(const char *raw) {
    if (!raw) return "camera";
    if (strcmp(raw, "doorbell") == 0) return "doorbell";
    if (strcmp(raw, "lightbulb") == 0) return "lightbulb";
    if (strcmp(raw, "nvr") == 0) return "nvr";
    return "camera";
}

udcp_scope_t udcp_parse_scope(const char *s) {
    if (!s) return UDCP_SCOPE_NONE;
    if (strcmp(s, "owner") == 0) return UDCP_SCOPE_OWNER;
    if (strcmp(s, "control") == 0 || strcmp(s, "ptz") == 0 || strcmp(s, "view_ptz") == 0 ||
        strcmp(s, "view_audio_ptz") == 0)
        return UDCP_SCOPE_CONTROL;
    if (strcmp(s, "view") == 0 || strcmp(s, "view_audio") == 0)
        return UDCP_SCOPE_VIEW;
    return UDCP_SCOPE_NONE;
}

udcp_action_t udcp_parse_action(const char *s) {
    if (!s) return UDCP_ACT_INVALID;
    if (strcmp(s, "get_state") == 0)     return UDCP_ACT_GET_STATE;
    if (strcmp(s, "snapshot") == 0)      return UDCP_ACT_SNAPSHOT;
    if (strcmp(s, "chime") == 0)         return UDCP_ACT_CHIME;
    if (strcmp(s, "siren") == 0)         return UDCP_ACT_SIREN;
    if (strcmp(s, "floodlight") == 0)    return UDCP_ACT_FLOODLIGHT;
    if (strcmp(s, "ir_mode") == 0)       return UDCP_ACT_IR_MODE;
    if (strcmp(s, "front_led") == 0)     return UDCP_ACT_FRONT_LED;
    if (strcmp(s, "ai_detect") == 0)     return UDCP_ACT_AI_DETECT;
    if (strcmp(s, "speak_ip") == 0)      return UDCP_ACT_SPEAK_IP;
    if (strcmp(s, "ble_setup") == 0)     return UDCP_ACT_BLE_SETUP;
    if (strcmp(s, "ota_status") == 0)    return UDCP_ACT_OTA_STATUS;
    if (strcmp(s, "reboot") == 0)        return UDCP_ACT_REBOOT;
    if (strcmp(s, "factory_reset") == 0) return UDCP_ACT_FACTORY_RESET;
    return UDCP_ACT_INVALID;
}

const char *udcp_action_name(udcp_action_t act) {
    switch (act) {
        case UDCP_ACT_GET_STATE:     return "get_state";
        case UDCP_ACT_SNAPSHOT:      return "snapshot";
        case UDCP_ACT_CHIME:         return "chime";
        case UDCP_ACT_SIREN:         return "siren";
        case UDCP_ACT_FLOODLIGHT:    return "floodlight";
        case UDCP_ACT_IR_MODE:       return "ir_mode";
        case UDCP_ACT_FRONT_LED:     return "front_led";
        case UDCP_ACT_AI_DETECT:     return "ai_detect";
        case UDCP_ACT_SPEAK_IP:      return "speak_ip";
        case UDCP_ACT_BLE_SETUP:     return "ble_setup";
        case UDCP_ACT_OTA_STATUS:    return "ota_status";
        case UDCP_ACT_REBOOT:        return "reboot";
        case UDCP_ACT_FACTORY_RESET: return "factory_reset";
        default:                     return "";
    }
}

udcp_scope_t udcp_action_min_scope(udcp_action_t act) {
    switch (act) {
        case UDCP_ACT_GET_STATE:
        case UDCP_ACT_SNAPSHOT:
            return UDCP_SCOPE_VIEW;
        case UDCP_ACT_CHIME:
        case UDCP_ACT_SIREN:
        case UDCP_ACT_FLOODLIGHT:
        case UDCP_ACT_IR_MODE:
        case UDCP_ACT_FRONT_LED:
        case UDCP_ACT_AI_DETECT:
            return UDCP_SCOPE_CONTROL;
        case UDCP_ACT_SPEAK_IP:
        case UDCP_ACT_BLE_SETUP:
        case UDCP_ACT_OTA_STATUS:
        case UDCP_ACT_REBOOT:
        case UDCP_ACT_FACTORY_RESET:
            return UDCP_SCOPE_OWNER;
        default:
            return UDCP_SCOPE_OWNER;
    }
}

int udcp_valid_event_type(const char *ev) {
    if (!ev) return 0;
    return strcmp(ev, "doorbell") == 0 ||
           strcmp(ev, "person") == 0 ||
           strcmp(ev, "motion") == 0 ||
           strcmp(ev, "chime") == 0 ||
           strcmp(ev, "tamper") == 0 ||
           strcmp(ev, "battery_low") == 0 ||
           strcmp(ev, "offline") == 0 ||
           strcmp(ev, "test") == 0;
}

void udcp_sanitize_id(const char *in, char *out, size_t outsz) {
    if (!out || outsz == 0) return;
    size_t j = 0;
    if (in) {
        for (size_t i = 0; in[i] && j + 1 < outsz; i++) {
            unsigned char c = (unsigned char)in[i];
            if (isalnum(c) || c == '_' || c == '-' || c == '.') {
                out[j++] = (char)c;
            }
        }
    }
    out[j] = '\0';
}

void udcp_json_escape(const char *in, char *out, size_t outsz) {
    if (!out || outsz == 0) return;
    size_t j = 0;
    if (in) {
        for (size_t i = 0; in[i] && j + 1 < outsz; i++) {
            unsigned char c = (unsigned char)in[i];
            if (c < 0x20 || c == 0x7f) continue;
            if (c == '"' || c == '\\') {
                if (j + 2 >= outsz) break;
                out[j++] = '\\';
                out[j++] = (char)c;
            } else {
                out[j++] = (char)c;
            }
        }
    }
    out[j] = '\0';
}

void udcp_caps_init_preset(udcp_caps_t *caps, const char *device_class,
                           const char *platform, const char *model,
                           const char *firmware, int has_ptz) {
    if (!caps) return;
    memset(caps, 0, sizeof(*caps));
    const char *dc = udcp_valid_device_class(device_class);
    snprintf(caps->device_class, sizeof(caps->device_class), "%s", dc);
    udcp_sanitize_id(platform && platform[0] ? platform : "swann-se3kpt",
                     caps->platform, sizeof(caps->platform));
    snprintf(caps->model, sizeof(caps->model), "%s", (model && model[0]) ? model : "OpenCCTV Camera");
    snprintf(caps->firmware, sizeof(caps->firmware), "%s", (firmware && firmware[0]) ? firmware : "udcp-1.0");

    uint32_t m = UDCP_CTRL_SNAPSHOT | UDCP_CTRL_REBOOT | UDCP_FEAT_EVENTS;
    if (strcmp(dc, "doorbell") == 0) {
        m |= UDCP_CTRL_CHIME | UDCP_CTRL_SIREN | UDCP_CTRL_IR_MODE | UDCP_CTRL_FRONT_LED |
             UDCP_CTRL_AI_DETECT | UDCP_CTRL_SPEAK_IP | UDCP_CTRL_TALK | UDCP_CTRL_BLE_SETUP |
             UDCP_CTRL_FACTORY_RESET | UDCP_FEAT_BATTERY;
    } else if (strcmp(caps->platform, "wyze-bulbcam-t41nq") == 0) {
        m |= UDCP_CTRL_FLOODLIGHT | UDCP_CTRL_SIREN | UDCP_CTRL_IR_MODE | UDCP_CTRL_FRONT_LED |
             UDCP_CTRL_TALK | UDCP_CTRL_OTA_STATUS | UDCP_CTRL_FACTORY_RESET;
        if (has_ptz) m |= UDCP_CTRL_PTZ;
    } else if (strcmp(dc, "lightbulb") == 0) {
        m |= UDCP_CTRL_FLOODLIGHT | UDCP_CTRL_SIREN | UDCP_CTRL_IR_MODE | UDCP_CTRL_TALK |
             UDCP_CTRL_OTA_STATUS | UDCP_CTRL_FACTORY_RESET | UDCP_FEAT_LTE_MODEM;
        if (has_ptz) m |= UDCP_CTRL_PTZ;
    } else if (strcmp(caps->platform, "fh8632v2") == 0) {
        m |= UDCP_CTRL_FLOODLIGHT | UDCP_CTRL_IR_MODE | UDCP_CTRL_TALK | UDCP_CTRL_FACTORY_RESET;
        if (has_ptz) m |= UDCP_CTRL_PTZ;
    } else if (strcmp(caps->platform, "t23-thingino") == 0) {
        m |= UDCP_CTRL_FLOODLIGHT | UDCP_CTRL_IR_MODE | UDCP_CTRL_OTA_STATUS;
        if (has_ptz) m |= UDCP_CTRL_PTZ;
    } else {
        /* Default Swann SE3KPT / generic PTZ camera */
        m |= UDCP_CTRL_SIREN | UDCP_CTRL_IR_MODE | UDCP_CTRL_FRONT_LED |
             UDCP_CTRL_SPEAK_IP | UDCP_CTRL_TALK | UDCP_CTRL_OTA_STATUS;
        if (has_ptz) m |= UDCP_CTRL_PTZ;
    }
    caps->mask = m;
}

int udcp_parse_ctrl(const char *json, udcp_ctrl_req_t *req) {
    if (!json || !req) return -1;
    memset(req, 0, sizeof(*req));

    char raw_action[40] = "", raw_scope[24] = "", raw_req[80] = "", raw_from[80] = "", raw_ch[64] = "";
    if (extract_json_str(json, "action", raw_action, sizeof(raw_action)) != 0) return -1;
    req->action = udcp_parse_action(raw_action);
    if (req->action == UDCP_ACT_INVALID) return -1;

    if (extract_json_str(json, "req_id", raw_req, sizeof(raw_req)) == 0)
        udcp_sanitize_id(raw_req, req->req_id, sizeof(req->req_id));
    if (extract_json_str(json, "from", raw_from, sizeof(raw_from)) == 0)
        udcp_sanitize_id(raw_from, req->from, sizeof(req->from));
    if (extract_json_str(json, "channel", raw_ch, sizeof(raw_ch)) == 0)
        udcp_sanitize_id(raw_ch, req->channel, sizeof(req->channel));
    if (extract_json_str(json, "scope", raw_scope, sizeof(raw_scope)) == 0)
        req->scope = udcp_parse_scope(raw_scope);

    /* Extract params object if present (search inside params sub-object first, fall back to top-level) */
    const char *scope_json = find_json_key(json, "params");
    if (!scope_json || *scope_json != '{') scope_json = json;

    int b = 0, n = 0;
    if (extract_json_bool(scope_json, "on", &b) == 0) { req->has_on = 1; req->val_on = b; }
    if (extract_json_bool(scope_json, "enabled", &b) == 0) { req->has_enabled = 1; req->val_enabled = b; }
    if (extract_json_int(scope_json, "duration_sec", &n) == 0) { req->has_duration = 1; req->duration_sec = n; }
    (void)extract_json_str(scope_json, "mode", req->mode, sizeof(req->mode));
    if (scope_json != json) {
        (void)extract_json_str(scope_json, "action", req->sub_action, sizeof(req->sub_action));
    }
    (void)extract_json_str(scope_json, "confirm", req->confirm, sizeof(req->confirm));
    return 0;
}

static int valid_tri_mode(const char *m) {
    return strcmp(m, "auto") == 0 || strcmp(m, "on") == 0 || strcmp(m, "off") == 0;
}

static int valid_front_led_mode(const char *m) {
    return valid_tri_mode(m) || strcmp(m, "blue") == 0 || strcmp(m, "red") == 0 || strcmp(m, "purple") == 0;
}

static int valid_speak_action(const char *a) {
    return strcmp(a, "now") == 0 || strcmp(a, "on") == 0 || strcmp(a, "off") == 0;
}

#define UDCP_SET_ERR(msg) do { if (err_out && err_sz > 0) snprintf(err_out, err_sz, "%s", (msg)); } while (0)

int udcp_authorize_ctrl(const udcp_caps_t *caps, const udcp_ctrl_req_t *req,
                        char *err_out, size_t err_sz) {
    if (err_out && err_sz > 0) err_out[0] = '\0';
    if (!caps || !req || req->action == UDCP_ACT_INVALID) {
        UDCP_SET_ERR("invalid_action");
        return -1;
    }

    udcp_scope_t min_sc = udcp_action_min_scope(req->action);
    if (req->scope < min_sc) {
        UDCP_SET_ERR(min_sc == UDCP_SCOPE_OWNER ? "owner_only" : "ctrl_forbidden");
        return -1;
    }

    /* Capability gate */
    uint32_t need = 0;
    switch (req->action) {
        case UDCP_ACT_GET_STATE:     need = 0; break;
        case UDCP_ACT_SNAPSHOT:      need = UDCP_CTRL_SNAPSHOT; break;
        case UDCP_ACT_CHIME:         need = UDCP_CTRL_CHIME; break;
        case UDCP_ACT_SIREN:         need = UDCP_CTRL_SIREN; break;
        case UDCP_ACT_FLOODLIGHT:    need = UDCP_CTRL_FLOODLIGHT; break;
        case UDCP_ACT_IR_MODE:       need = UDCP_CTRL_IR_MODE; break;
        case UDCP_ACT_FRONT_LED:     need = UDCP_CTRL_FRONT_LED; break;
        case UDCP_ACT_AI_DETECT:     need = UDCP_CTRL_AI_DETECT; break;
        case UDCP_ACT_SPEAK_IP:      need = UDCP_CTRL_SPEAK_IP; break;
        case UDCP_ACT_BLE_SETUP:     need = UDCP_CTRL_BLE_SETUP; break;
        case UDCP_ACT_OTA_STATUS:    need = UDCP_CTRL_OTA_STATUS; break;
        case UDCP_ACT_REBOOT:        need = UDCP_CTRL_REBOOT; break;
        case UDCP_ACT_FACTORY_RESET: need = UDCP_CTRL_FACTORY_RESET; break;
        default:                     UDCP_SET_ERR("invalid_action"); return -1;
    }
    if (need && (caps->mask & need) == 0) {
        UDCP_SET_ERR("ctrl_unsupported");
        return -1;
    }

    /* Parameter validation */
    switch (req->action) {
        case UDCP_ACT_SIREN:
            if (!req->has_on) { UDCP_SET_ERR("invalid_params"); return -1; }
            if (req->has_duration && (req->duration_sec < 1 || req->duration_sec > 60)) {
                UDCP_SET_ERR("invalid_params");
                return -1;
            }
            break;
        case UDCP_ACT_FLOODLIGHT:
        case UDCP_ACT_BLE_SETUP:
            if (!req->has_on) { UDCP_SET_ERR("invalid_params"); return -1; }
            break;
        case UDCP_ACT_IR_MODE:
            if (!valid_tri_mode(req->mode)) { UDCP_SET_ERR("invalid_params"); return -1; }
            break;
        case UDCP_ACT_FRONT_LED:
            if (!valid_front_led_mode(req->mode)) { UDCP_SET_ERR("invalid_params"); return -1; }
            break;
        case UDCP_ACT_AI_DETECT:
            if (!req->has_enabled) { UDCP_SET_ERR("invalid_params"); return -1; }
            break;
        case UDCP_ACT_SPEAK_IP:
            if (!valid_speak_action(req->sub_action)) { UDCP_SET_ERR("invalid_params"); return -1; }
            break;
        case UDCP_ACT_FACTORY_RESET:
            if (strcmp(req->confirm, "RESET") != 0) { UDCP_SET_ERR("confirm_required"); return -1; }
            break;
        default:
            break;
    }
    return 0;
}
#undef UDCP_SET_ERR

static int buf_appendf(char *buf, size_t sz, size_t *pos, const char *fmt, ...) {
    if (*pos >= sz) return -1;
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf + *pos, sz - *pos, fmt, ap);
    va_end(ap);
    if (n < 0 || (size_t)n >= sz - *pos) return -1;
    *pos += (size_t)n;
    return 0;
}

int udcp_format_caps(const udcp_caps_t *caps, const char *to_peer,
                     char *out, size_t outsz) {
    if (!caps || !out || outsz < 64) return -1;
    char emodel[128], efw[128], ech[64], eto[64];
    udcp_json_escape(caps->model, emodel, sizeof(emodel));
    udcp_json_escape(caps->firmware, efw, sizeof(efw));
    udcp_sanitize_id(caps->channel, ech, sizeof(ech));
    udcp_sanitize_id(to_peer ? to_peer : "", eto, sizeof(eto));

    size_t pos = 0;
    if (buf_appendf(out, outsz, &pos, "{\"type\":\"device_caps\",\"proto\":\"%s\"", UDCP_PROTO_VERSION) != 0) return -1;
    if (eto[0]) {
        if (buf_appendf(out, outsz, &pos, ",\"to\":\"%s\"", eto) != 0) return -1;
    }
    if (buf_appendf(out, outsz, &pos,
                    ",\"channel\":\"%s\",\"device_class\":\"%s\",\"platform\":\"%s\","
                    "\"model\":\"%s\",\"firmware\":\"%s\",\"features\":[\"video\",\"audio\"",
                    ech, udcp_valid_device_class(caps->device_class), caps->platform, emodel, efw) != 0)
        return -1;

    static const struct { uint32_t bit; const char *name; } feat_tbl[] = {
        { UDCP_CTRL_TALK,          "talk" },
        { UDCP_CTRL_PTZ,           "ptz" },
        { UDCP_CTRL_CHIME,         "chime" },
        { UDCP_CTRL_SIREN,         "siren" },
        { UDCP_CTRL_FLOODLIGHT,    "floodlight" },
        { UDCP_CTRL_IR_MODE,       "ir_led" },
        { UDCP_CTRL_FRONT_LED,     "front_led" },
        { UDCP_CTRL_AI_DETECT,     "ai_person" },
        { UDCP_CTRL_SPEAK_IP,      "speak_ip" },
        { UDCP_FEAT_BATTERY,       "battery" },
        { UDCP_FEAT_LTE_MODEM,     "lte_modem" },
        { UDCP_CTRL_BLE_SETUP,     "ble_setup" },
        { UDCP_CTRL_SNAPSHOT,      "snapshot" },
        { UDCP_FEAT_RECORDINGS,    "recordings" },
        { UDCP_FEAT_EVENTS,        "events" },
        { UDCP_FEAT_MULTI_CH,      "multi_channel" },
        { UDCP_CTRL_OTA_STATUS,    "ota" },
        { UDCP_CTRL_REBOOT,        "reboot" },
        { UDCP_CTRL_FACTORY_RESET, "factory_reset" },
    };
    for (size_t i = 0; i < sizeof(feat_tbl) / sizeof(feat_tbl[0]); i++) {
        if (caps->mask & feat_tbl[i].bit) {
            if (buf_appendf(out, outsz, &pos, ",\"%s\"", feat_tbl[i].name) != 0) return -1;
        }
    }

    uint32_t m = caps->mask;
    if (buf_appendf(out, outsz, &pos,
                    "],\"controls\":{\"chime\":%s,\"siren\":%s,\"floodlight\":%s,"
                    "\"ir_mode\":%s,\"front_led\":%s,\"ai_detect\":%s,\"speak_ip\":%s,"
                    "\"ptz\":%s,\"talk\":%s,\"ble_setup\":%s,\"snapshot\":%s,"
                    "\"ota_status\":%s,\"reboot\":%s,\"factory_reset\":%s}}",
                    (m & UDCP_CTRL_CHIME) ? "true" : "false",
                    (m & UDCP_CTRL_SIREN) ? "true" : "false",
                    (m & UDCP_CTRL_FLOODLIGHT) ? "true" : "false",
                    (m & UDCP_CTRL_IR_MODE) ? "[\"auto\",\"on\",\"off\"]" : "[]",
                    (m & UDCP_CTRL_FRONT_LED) ? "[\"auto\",\"on\",\"off\"]" : "[]",
                    (m & UDCP_CTRL_AI_DETECT) ? "true" : "false",
                    (m & UDCP_CTRL_SPEAK_IP) ? "true" : "false",
                    (m & UDCP_CTRL_PTZ) ? "true" : "false",
                    (m & UDCP_CTRL_TALK) ? "true" : "false",
                    (m & UDCP_CTRL_BLE_SETUP) ? "true" : "false",
                    (m & UDCP_CTRL_SNAPSHOT) ? "true" : "false",
                    (m & UDCP_CTRL_OTA_STATUS) ? "true" : "false",
                    (m & UDCP_CTRL_REBOOT) ? "true" : "false",
                    (m & UDCP_CTRL_FACTORY_RESET) ? "true" : "false") != 0)
        return -1;
    return (int)pos;
}

int udcp_format_state(const udcp_state_t *st, char *out, size_t outsz) {
    if (!st || !out || outsz < 64) return -1;
    char ech[64], ecar[96];
    udcp_sanitize_id(st->channel, ech, sizeof(ech));
    udcp_json_escape(st->lte_carrier, ecar, sizeof(ecar));
    size_t pos = 0;
    if (buf_appendf(out, outsz, &pos,
                    "{\"type\":\"device_state\",\"channel\":\"%s\",\"ts\":%lld,\"device_class\":\"%s\"",
                    ech, (long long)st->ts, udcp_valid_device_class(st->device_class)) != 0)
        return -1;
    if (st->ir_mode[0] && valid_tri_mode(st->ir_mode))
        if (buf_appendf(out, outsz, &pos, ",\"ir_mode\":\"%s\"", st->ir_mode) != 0) return -1;
    if (st->front_led[0] && valid_front_led_mode(st->front_led))
        if (buf_appendf(out, outsz, &pos, ",\"front_led\":\"%s\"", st->front_led) != 0) return -1;
    if (st->has_floodlight)
        if (buf_appendf(out, outsz, &pos, ",\"floodlight\":%s", st->floodlight ? "true" : "false") != 0) return -1;
    if (st->has_siren)
        if (buf_appendf(out, outsz, &pos, ",\"siren\":%s", st->siren ? "true" : "false") != 0) return -1;
    if (st->has_ai_detect)
        if (buf_appendf(out, outsz, &pos, ",\"ai_detect\":%s", st->ai_detect ? "true" : "false") != 0) return -1;
    if (st->has_speak_ip)
        if (buf_appendf(out, outsz, &pos, ",\"speak_ip\":%s", st->speak_ip ? "true" : "false") != 0) return -1;
    if (st->has_ble_setup)
        if (buf_appendf(out, outsz, &pos, ",\"ble_setup\":%s", st->ble_setup ? "true" : "false") != 0) return -1;
    if (st->has_battery) {
        int pct = st->battery_pct < 0 ? 0 : (st->battery_pct > 100 ? 100 : st->battery_pct);
        if (buf_appendf(out, outsz, &pos, ",\"battery_pct\":%d,\"charging\":%s",
                        pct, st->charging ? "true" : "false") != 0) return -1;
    }
    if (st->has_wifi_rssi)
        if (buf_appendf(out, outsz, &pos, ",\"wifi_rssi\":%d", st->wifi_rssi) != 0) return -1;
    if (st->has_lte)
        if (buf_appendf(out, outsz, &pos, ",\"lte_rssi\":%d,\"lte_carrier\":\"%s\"",
                        st->lte_rssi, ecar) != 0) return -1;
    if (st->has_storage) {
        int sp = st->storage_pct < 0 ? 0 : (st->storage_pct > 100 ? 100 : st->storage_pct);
        if (buf_appendf(out, outsz, &pos, ",\"storage_pct\":%d", sp) != 0) return -1;
    }
    if (st->has_uptime)
        if (buf_appendf(out, outsz, &pos, ",\"uptime_sec\":%lld", (long long)st->uptime_sec) != 0) return -1;
    if (buf_appendf(out, outsz, &pos, "}") != 0) return -1;
    return (int)pos;
}

int udcp_format_ctrl_result(const char *to_peer, const char *req_id,
                            const char *channel, const char *action,
                            int ok, const char *err_code, const char *msg,
                            const char *state_json_or_null,
                            char *out, size_t outsz) {
    if (!out || outsz < 64) return -1;
    char eto[65], ereq[65], ech[49], eact[33], eerr[33], emsg[200];
    udcp_sanitize_id(to_peer ? to_peer : "", eto, sizeof(eto));
    udcp_sanitize_id(req_id ? req_id : "", ereq, sizeof(ereq));
    udcp_sanitize_id(channel ? channel : "", ech, sizeof(ech));
    udcp_sanitize_id(action ? action : "", eact, sizeof(eact));
    udcp_sanitize_id(err_code ? err_code : "", eerr, sizeof(eerr));
    udcp_json_escape(msg ? msg : "", emsg, sizeof(emsg));

    size_t pos = 0;
    if (buf_appendf(out, outsz, &pos, "{\"type\":\"device_ctrl_result\"") != 0) return -1;
    if (eto[0] && buf_appendf(out, outsz, &pos, ",\"to\":\"%s\"", eto) != 0) return -1;
    if (ereq[0] && buf_appendf(out, outsz, &pos, ",\"req_id\":\"%s\"", ereq) != 0) return -1;
    if (ech[0] && buf_appendf(out, outsz, &pos, ",\"channel\":\"%s\"", ech) != 0) return -1;
    if (eact[0] && buf_appendf(out, outsz, &pos, ",\"action\":\"%s\"", eact) != 0) return -1;
    if (buf_appendf(out, outsz, &pos, ",\"ok\":%s,\"error\":\"%s\",\"msg\":\"%s\"",
                    ok ? "true" : "false", eerr, emsg) != 0) return -1;
    if (state_json_or_null && state_json_or_null[0] == '{') {
        if (buf_appendf(out, outsz, &pos, ",\"state\":%s", state_json_or_null) != 0) return -1;
    }
    if (buf_appendf(out, outsz, &pos, "}") != 0) return -1;
    return (int)pos;
}

int udcp_format_cam_event(const char *id, int64_t ts, const char *iso,
                          const char *channel, const char *event_type,
                          const char *detail, const char *clip_hint,
                          char *out, size_t outsz) {
    if (!out || outsz < 64 || !udcp_valid_event_type(event_type)) return -1;
    char eid[65], ech[49], eiso[48], edet[200], eclip[48];
    udcp_sanitize_id(id && id[0] ? id : "ev0", eid, sizeof(eid));
    udcp_sanitize_id(channel ? channel : "", ech, sizeof(ech));
    udcp_json_escape(iso ? iso : "", eiso, sizeof(eiso));
    udcp_json_escape(detail ? detail : "", edet, sizeof(edet));
    udcp_json_escape(clip_hint ? clip_hint : "", eclip, sizeof(eclip));

    size_t pos = 0;
    if (buf_appendf(out, outsz, &pos,
                    "{\"type\":\"cam_event\",\"id\":\"%s\",\"ts\":%lld,\"iso\":\"%s\","
                    "\"channel\":\"%s\",\"event\":\"%s\",\"detail\":\"%s\"",
                    eid, (long long)ts, eiso, ech, event_type, edet) != 0)
        return -1;
    if (eclip[0] && buf_appendf(out, outsz, &pos, ",\"clip_hint\":\"%s\"", eclip) != 0) return -1;
    if (buf_appendf(out, outsz, &pos, "}") != 0) return -1;
    return (int)pos;
}
