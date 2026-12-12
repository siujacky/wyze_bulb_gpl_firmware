/* SPDX-License-Identifier: MIT
 * cctv_udcp.h - Zero-allocation C99 SDK for Unified Device Control Protocol v1 (UDCP v1).
 * Designed for 2-8 MiB flash / 32-64 MiB RAM embedded cameras & doorbells
 * (Swann SE3KPT, AX513CE Doorbell, AK3918 4G Lightbulb, FH8632v2 OpenIPC, T23 Thingino).
 */
#ifndef CCTV_UDCP_H
#define CCTV_UDCP_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define UDCP_PROTO_VERSION "udcp/1"

/* Feature / Control bitmask for compact embedded representation */
#define UDCP_CTRL_CHIME         (1u << 0)
#define UDCP_CTRL_SIREN         (1u << 1)
#define UDCP_CTRL_FLOODLIGHT    (1u << 2)
#define UDCP_CTRL_IR_MODE       (1u << 3)
#define UDCP_CTRL_FRONT_LED     (1u << 4)
#define UDCP_CTRL_AI_DETECT     (1u << 5)
#define UDCP_CTRL_SPEAK_IP      (1u << 6)
#define UDCP_CTRL_PTZ           (1u << 7)
#define UDCP_CTRL_TALK          (1u << 8)
#define UDCP_CTRL_BLE_SETUP     (1u << 9)
#define UDCP_CTRL_SNAPSHOT      (1u << 10)
#define UDCP_CTRL_OTA_STATUS    (1u << 11)
#define UDCP_CTRL_REBOOT        (1u << 12)
#define UDCP_CTRL_FACTORY_RESET (1u << 13)
#define UDCP_FEAT_BATTERY       (1u << 14)
#define UDCP_FEAT_LTE_MODEM     (1u << 15)
#define UDCP_FEAT_EVENTS        (1u << 16)
#define UDCP_FEAT_RECORDINGS    (1u << 17)
#define UDCP_FEAT_MULTI_CH      (1u << 18)

typedef enum {
    UDCP_SCOPE_NONE = 0,
    UDCP_SCOPE_VIEW = 1,
    UDCP_SCOPE_CONTROL = 2,
    UDCP_SCOPE_OWNER = 3
} udcp_scope_t;

typedef enum {
    UDCP_ACT_INVALID = 0,
    UDCP_ACT_GET_STATE,
    UDCP_ACT_SNAPSHOT,
    UDCP_ACT_CHIME,
    UDCP_ACT_SIREN,
    UDCP_ACT_FLOODLIGHT,
    UDCP_ACT_IR_MODE,
    UDCP_ACT_FRONT_LED,
    UDCP_ACT_AI_DETECT,
    UDCP_ACT_SPEAK_IP,
    UDCP_ACT_BLE_SETUP,
    UDCP_ACT_OTA_STATUS,
    UDCP_ACT_REBOOT,
    UDCP_ACT_FACTORY_RESET
} udcp_action_t;

typedef struct {
    char     device_class[16]; /* "camera" | "doorbell" | "lightbulb" | "nvr" */
    char     platform[40];     /* e.g. "ax513ce", "swann-se3kpt", "ak3918-4g" */
    char     model[64];
    char     firmware[64];
    char     channel[48];      /* "" for standalone cameras */
    uint32_t mask;             /* UDCP_CTRL_* | UDCP_FEAT_* bitmask */
} udcp_caps_t;

typedef struct {
    char          req_id[65];
    char          from[65];
    char          channel[49];
    udcp_scope_t  scope;
    udcp_action_t action;
    int           has_on;
    int           val_on;          /* 0 or 1 */
    int           has_enabled;
    int           val_enabled;     /* 0 or 1 */
    int           has_duration;
    int           duration_sec;    /* 1..60 */
    char          mode[12];        /* "auto" | "on" | "off" */
    char          sub_action[12];  /* "now" | "on" | "off" */
    char          confirm[16];     /* must be "RESET" for factory_reset */
} udcp_ctrl_req_t;

typedef struct {
    char     device_class[16];
    char     channel[49];
    int64_t  ts;
    char     ir_mode[12];          /* "" if unsupported */
    char     front_led[12];        /* "" if unsupported */
    int      has_floodlight;
    int      floodlight;
    int      has_siren;
    int      siren;
    int      has_ai_detect;
    int      ai_detect;
    int      has_speak_ip;
    int      speak_ip;
    int      has_ble_setup;
    int      ble_setup;
    int      has_battery;
    int      battery_pct;          /* 0..100 */
    int      charging;             /* 0 or 1 */
    int      has_wifi_rssi;
    int      wifi_rssi;            /* -120..0 */
    int      has_lte;
    int      lte_rssi;             /* -140..0 */
    char     lte_carrier[48];
    int      has_storage;
    int      storage_pct;          /* 0..100 */
    int      has_uptime;
    int64_t  uptime_sec;
} udcp_state_t;

/* Pure lookup & validation helpers */
const char   *udcp_valid_device_class(const char *raw);
udcp_scope_t  udcp_parse_scope(const char *s);
udcp_action_t udcp_parse_action(const char *s);
const char   *udcp_action_name(udcp_action_t act);
udcp_scope_t  udcp_action_min_scope(udcp_action_t act);
int           udcp_valid_event_type(const char *ev);
void          udcp_sanitize_id(const char *in, char *out, size_t outsz);
void          udcp_json_escape(const char *in, char *out, size_t outsz);

/* Preset platform capability initializers */
void udcp_caps_init_preset(udcp_caps_t *caps, const char *device_class,
                           const char *platform, const char *model,
                           const char *firmware, int has_ptz);

/* Parse incoming JSON `device_ctrl` text frame into udcp_ctrl_req_t.
 * Returns 0 on success, -1 on malformed/unknown action. */
int udcp_parse_ctrl(const char *json, udcp_ctrl_req_t *req);

/* Check RBAC scope, capability mask, and parameter constraints.
 * Returns 0 if allowed; otherwise returns -1 and writes a sanitized UDCP error code to err_out. */
int udcp_authorize_ctrl(const udcp_caps_t *caps, const udcp_ctrl_req_t *req,
                        char *err_out, size_t err_sz);

/* JSON serializers (return bytes written excluding NUL, or -1 if buffer too small) */
int udcp_format_caps(const udcp_caps_t *caps, const char *to_peer,
                     char *out, size_t outsz);
int udcp_format_state(const udcp_state_t *st, char *out, size_t outsz);
int udcp_format_ctrl_result(const char *to_peer, const char *req_id,
                            const char *channel, const char *action,
                            int ok, const char *err_code, const char *msg,
                            const char *state_json_or_null,
                            char *out, size_t outsz);
int udcp_format_cam_event(const char *id, int64_t ts, const char *iso,
                          const char *channel, const char *event_type,
                          const char *detail, const char *clip_hint,
                          char *out, size_t outsz);

#ifdef __cplusplus
}
#endif

#endif /* CCTV_UDCP_H */
