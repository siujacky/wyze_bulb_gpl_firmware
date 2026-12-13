#!/bin/sh
# SPDX-License-Identifier: MIT
# Unified POSIX sh REST API for Wyze Bulb Cam (T41NQ Thingino GPL + Apple HIG Web UI).
# Zero shell injection (no eval), strict CSRF header on POST, HTTP 403 password-first
# gating on /api/fusscam*, and confirm=RESET enforcement on /api/factory_reset.

set -u

ROOT="${WYZE_API_ROOT:-}"
BULBCTL="${WYZE_BULBCTL_BIN:-/usr/sbin/wyze-bulb-ctl}"
USB_SDCARD="${WYZE_USB_SDCARD_BIN:-/usr/sbin/usb-sdcard}"
CONSOLE_AUTH="${WYZE_CONSOLE_AUTH_BIN:-/usr/sbin/console-auth}"
APPFLASH="${WYZE_APPFLASH_BIN:-/usr/sbin/wyze-app-flash}"
AI_CTL="${WYZE_AI_CTL_BIN:-/usr/sbin/wyze-ai-ctl}"
WIFI_APPLY="${WYZE_WIFI_APPLY_BIN:-/usr/sbin/wyze-wifi-apply}"
SSH_CTL="${WYZE_SSH_CTL_BIN:-/usr/sbin/ssh-ctl}"
FUSSLINK="${WYZE_FUSSLINK_BIN:-/usr/bin/thingino-fusslink}"
RESET_BIN="${WYZE_RESET_BIN:-/usr/sbin/cctv-factory-reset}"
PW_MARKER="${ROOT}/etc/wyze-bulb-pw.set"
AUTH_CONF="${ROOT}/etc/wyze-bulb-auth.conf"
ADOPT_CONF="${ROOT}/etc/wyze-adopt.conf"
HTTPD_CONF="${ROOT}/etc/httpd.conf"
ONVIF_JSON="${ROOT}/etc/onvif.json"
ONVIF_DISABLED="${ROOT}/etc/wyze-onvif-disabled"
UI_CONF="${ROOT}/etc/wyze-bulb-ui.conf"
WIFI_CONF="${ROOT}/etc/wyze-bulb-wifi.conf"
SSH_CONF="${ROOT}/etc/wyze-bulb-ssh.conf"
SSH_KEYS="${ROOT}/root/.ssh/authorized_keys"
FL_CONF="${ROOT}/etc/fusslink.conf"
FL_STATUS="${ROOT}/run/fusslink/status"
FL_CA="${ROOT}/etc/fusslink_ca.pem"
EVENTS_FILE="${ROOT}/run/fusslink/events.jsonl"
THINGINO_JSON="${ROOT}/etc/thingino.json"
PRUDYNT_JSON="${ROOT}/etc/prudynt.json"

METHOD="${REQUEST_METHOD:-GET}"
URI="${REQUEST_URI:-/api/status}"
PATH_ONLY="${URI%%\?*}"

json_esc() {
	printf '%s' "$1" | awk 'BEGIN {
		bs = sprintf("%c", 92); qt = sprintf("%c", 34)
		for (k = 1; k < 32; k++) ctrl[sprintf("%c", k)] = sprintf("%su%04x", bs, k)
		ctrl[sprintf("%c", 8)]  = bs "b"
		ctrl[sprintf("%c", 9)]  = bs "t"
		ctrl[sprintf("%c", 12)] = bs "f"
		ctrl[sprintf("%c", 13)] = bs "r"
		first = 1
	}
	{
		if (!first) printf "%sn", bs
		first = 0
		n = length($0)
		for (i = 1; i <= n; i++) {
			c = substr($0, i, 1)
			if (c == bs) printf "%s%s", bs, bs
			else if (c == qt) printf "%s%s", bs, qt
			else if (c in ctrl) printf "%s", ctrl[c]
			else printf "%s", c
		}
	}'
}

has_cntrl() {
	printf '%sX' "$1" | awk 'BEGIN {
		for (i = 1; i < 32; i++) bad[sprintf("%c", i)] = 1
		bad[sprintf("%c", 127)] = 1
		rc = 1
	}
	{
		if (NR > 1) { rc = 0; exit }
		n = length($0)
		for (i = 1; i <= n; i++) {
			if (substr($0, i, 1) in bad) { rc = 0; exit }
		}
	}
	END { exit rc }'
}

mono_now() {
	if [ -r /proc/uptime ]; then
		awk '{printf "%d", $1}' /proc/uptime
	else
		date +%s 2>/dev/null || echo 0
	fi
}

df_avail_kb() {
	df -k "$1" 2>/dev/null | awk 'NR>1 && NF>=4 { a=$(NF-2) } END { print a }'
}

send_json() {
	status="${2:-200 OK}"
	printf 'Status: %s\r\n' "$status"
	printf 'Content-Type: application/json; charset=utf-8\r\n'
	printf 'Cache-Control: no-store\r\n'
	printf 'X-Content-Type-Options: nosniff\r\n'
	printf 'Connection: close\r\n\r\n'
	printf '%s\n' "$1"
	exit 0
}

send_err() {
	send_json "{\"ok\":false,\"error\":\"$(json_esc "$1")\"}" "${2:-400 Bad Request}"
}

send_unauth() {
	printf 'Status: 401 Unauthorized\r\n'
	printf 'WWW-Authenticate: Basic realm="Protected Area"\r\n'
	printf 'Content-Type: application/json; charset=utf-8\r\n'
	printf 'Cache-Control: no-store\r\n'
	printf 'Connection: close\r\n\r\n'
	printf '{"ok":false,"error":"unauthorized"}\n'
	exit 0
}

conf_get() {
	file="$1"; key="$2"; def="$3"
	if [ -f "$file" ]; then
		v=$(awk -F= -v k="$key" '$1 == k { sub(/^[^=]*=/, ""); print; exit }' "$file")
		[ -n "$v" ] && { printf '%s' "$v"; return; }
	fi
	printf '%s' "$def"
}

conf_set() {
	file="$1"; key="$2"; val="$3"
	mkdir -p "$(dirname "$file")"
	clean_val=$(printf '%s' "$val" | tr -d '\r\n')
	tmp="${file}.tmp.$$"
	if [ -f "$file" ]; then
		awk -F= -v k="$key" '$1 != k { print }' "$file" > "$tmp"
	else
		: > "$tmp"
	fi
	printf '%s=%s\n' "$key" "$clean_val" >> "$tmp" || { rm -f "$tmp"; return 1; }
	mv -f "$tmp" "$file"
}

auth_is_enabled() {
	[ -f "$AUTH_CONF" ] && grep -q '^auth_enabled=1$' "$AUTH_CONF" 2>/dev/null
}

is_managed() {
	[ -f "$ADOPT_CONF" ] && grep -q '^managed=1$' "$ADOPT_CONF" 2>/dev/null
}

html_esc() {
	printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g; s/"/\&quot;/g; s/'"'"'/\&#39;/g'
}

get_wlan_mac() {
	_m=""
	if [ -z "$ROOT" ] && [ -r /sys/class/net/wlan0/address ]; then
		_m=$(tr -d '\r\n' < /sys/class/net/wlan0/address 2>/dev/null | tr 'A-Z' 'a-z')
	fi
	[ -n "$_m" ] || _m=$(conf_get "$UI_CONF" "mac" "")
	printf '%s' "$_m"
}

write_adopted_splash() {
	_nh=$(html_esc "$1")
	_cn=$(html_esc "$2")
	_mc=$(html_esc "$3")
	_sn=$(html_esc "$4")
	_splash_dst="${ROOT}/var/www/index.html"
	if [ -z "$ROOT" ]; then
		_splash_dst="/tmp/adopted-splash.html"
		mkdir -p /tmp /var/www
	else
		mkdir -p "${ROOT}/var/www"
	fi
	_stmp="${_splash_dst}.tmp.$$"
	(
		umask 022
		cat > "$_stmp" <<EOF
<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="color-scheme" content="light dark"><title>Managed Camera</title><style>
:root{color-scheme:light dark;--bg:#f5f5f7;--card:#fff;--fg:#1d1d1f;--muted:#6e6e73;--border:rgba(0,0,0,.08);--accent:#0071e3;--pill:rgba(175,82,222,.14);--pillfg:#6e38c9}
@media(prefers-color-scheme:dark){:root{--bg:#000;--card:#1c1c1e;--fg:#f5f5f7;--muted:#98989d;--border:rgba(255,255,255,.12);--accent:#0a84ff;--pill:rgba(191,90,242,.2);--pillfg:#da8fff}}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;padding:20px;background:var(--bg);color:var(--fg);font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text",system-ui,sans-serif}
.card{max-width:440px;width:100%;background:var(--card);border:1px solid var(--border);border-radius:20px;padding:28px;text-align:center;box-shadow:0 12px 36px rgba(0,0,0,.1)}
.pill{display:inline-block;padding:4px 12px;border-radius:980px;background:var(--pill);color:var(--pillfg);font-size:12px;font-weight:700;margin-bottom:12px}
h1{margin:0 0 8px;font-size:22px;font-weight:700}p{margin:8px 0;font-size:14px;color:var(--muted);line-height:1.5}
.host{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-weight:600;color:var(--accent)}
.meta{margin-top:16px;padding-top:14px;border-top:1px solid var(--border);font-size:12px;color:var(--muted)}
</style></head><body><div class="card"><div class="pill">NVR Managed &middot; Web UI Locked</div><h1>Adopted by NVR</h1><p>This camera is centrally managed by <span class="host">${_nh}</span>. Open your NVR dashboard to view streams, control the E26 light bulb, or adjust settings.</p><div class="meta">${_cn}${_mc:+ &middot; ${_mc}}${_sn:+ &middot; since ${_sn}}<br>Hold the physical Reset button for 20 seconds to factory-reset and release.</div></div></body></html>
EOF
	) || { rm -f "$_stmp"; return 1; }
	chmod 0644 "$_stmp" 2>/dev/null || true
	mv -f "$_stmp" "$_splash_dst" || { rm -f "$_stmp"; return 1; }
	if [ -z "$ROOT" ]; then
		if grep -qs ' /var/www/index.html ' /proc/mounts 2>/dev/null; then
			umount /var/www/index.html 2>/dev/null || true
		fi
		# Zero JFFS2 flash write & zero SquashFS OTA shadowing via tmpfs file bind-mount
		mount -o bind /tmp/adopted-splash.html /var/www/index.html 2>/dev/null || return 1
	fi
	return 0
}

restore_webui_index() {
	if [ -z "$ROOT" ]; then
		if grep -qs ' /var/www/index.html ' /proc/mounts 2>/dev/null; then
			umount /var/www/index.html 2>/dev/null || umount -l /var/www/index.html 2>/dev/null || true
		fi
		rm -f /tmp/adopted-splash.html 2>/dev/null || true
		# Clean up any legacy overlay copy so /rom SquashFS index.html shines through cleanly
		rm -f /overlay/upper/var/www/index.html /overlay/var/www/index.html 2>/dev/null || true
	elif [ -r "${ROOT}/rom/var/www/index.html" ]; then
		mkdir -p "${ROOT}/var/www"
		cp -f "${ROOT}/rom/var/www/index.html" "${ROOT}/var/www/index.html" 2>/dev/null || true
	fi
}

check_http_basic_auth() {
	auth_is_enabled || return 0
	# Allow ONVIF GetSnapshotUri clients using ?token=<thingino-api.key> on /api/snapshot(.jpg)
	if { [ "$PATH_ONLY" = "/api/snapshot.jpg" ] || [ "$PATH_ONLY" = "/api/snapshot" ]; } && [ -r "${ROOT}/etc/thingino-api.key" ]; then
		_qs="${QUERY_STRING:-}"
		[ -z "$_qs" ] && [ "$URI" != "$PATH_ONLY" ] && _qs="${URI#*\?}"
		_tok=$(printf '%s' "$_qs" | tr '&' '\n' | awk -F= '$1=="token"{print $2; exit}')
		_want_tok=$(tr -d '\r\n' < "${ROOT}/etc/thingino-api.key" 2>/dev/null || true)
		[ -n "$_tok" ] && [ -n "$_want_tok" ] && [ "$_tok" = "$_want_tok" ] && return 0
	fi
	_hdr="${HTTP_AUTHORIZATION:-}"
	case "$_hdr" in
		*" "*)
			_scheme=$(printf '%s' "${_hdr%% *}" | tr 'A-Z' 'a-z')
			[ "$_scheme" = "basic" ] || send_unauth
			_b64="${_hdr#* }"
			;;
		*) send_unauth ;;
	esac
	_dec=$(printf '%s' "$_b64" | base64 -d 2>/dev/null || true)
	case "$_dec" in
		*:*)
			_u="${_dec%%:*}"
			_p="${_dec#*:}"
			;;
		*) send_unauth ;;
	esac
	_want_u=$(conf_get "$AUTH_CONF" "admin_user" "admin")
	_salt=$(conf_get "$AUTH_CONF" "admin_salt" "")
	_want_h=$(conf_get "$AUTH_CONF" "admin_sha256" "")
	[ "$_u" = "$_want_u" ] || send_unauth
	[ -n "$_salt" ] && [ -n "$_want_h" ] || send_unauth
	_got_h=$(printf '%s:%s' "$_salt" "$_p" | sha256sum 2>/dev/null | awk '{print $1}')
	[ "$_got_h" = "$_want_h" ] || send_unauth
}

[ "$METHOD" = "OPTIONS" ] && send_err "method_not_allowed" "405 Method Not Allowed"

# Unauthenticated read-only NVR discovery endpoint (always allowed, even when managed=1 or password-locked)
if [ "$PATH_ONLY" = "/api/adopt/info" ]; then
	[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || send_err "method_not_allowed" "405 Method Not Allowed"
	_an=$(conf_get "$UI_CONF" "name" "Wyze Bulb Cam")
	_am=$(get_wlan_mac)
	_amg="false"; is_managed && _amg="true"
	_anh=$(conf_get "$ADOPT_CONF" "nvr_host" "")
	_ans=$(conf_get "$ADOPT_CONF" "managed_since" "")
	_apw="false"; auth_is_enabled && _apw="true"
	_ac0=$(conf_get "$UI_CONF" "rtsp_ch0" "ch0")
	_ac1=$(conf_get "$UI_CONF" "rtsp_ch1" "ch1")
	_aonv="true"; [ -f "$ONVIF_DISABLED" ] && _aonv="false"
	send_json "{\"ok\":true,\"model\":\"WYZE-BULBCAM-T41NQ\",\"platform\":\"wyze-bulbcam-t41nq\",\"device_class\":\"lightbulb\",\"firmware\":\"wyze-bulbcam-thingino v1.0\",\"fw_version\":\"wyze-bulbcam-thingino v1.0\",\"mac\":\"$(json_esc "$_am")\",\"name\":\"$(json_esc "$_an")\",\"managed\":${_amg},\"nvr_host\":\"$(json_esc "$_anh")\",\"managed_since\":\"$(json_esc "$_ans")\",\"password_set\":${_apw},\"rtsp_hd\":\"/$(json_esc "$_ac0")\",\"rtsp_sd\":\"/$(json_esc "$_ac1")\",\"capabilities\":{\"ptz\":false,\"floodlight\":true,\"onvif\":${_aonv},\"audio_in\":true,\"audio_backchannel\":true,\"events\":true,\"ai_vision\":true,\"pwm_lighting\":true,\"ota\":true}}"
fi

# In NVR-managed mode, fail closed: restrict all other /api/* endpoints to the managing NVR IP (plus local loopback)
if is_managed; then
	_m_ip=$(conf_get "$ADOPT_CONF" "nvr_ip" "")
	_peer="${REMOTE_ADDR:-}"
	case "$_peer" in
		::ffff:*|::FFFF:*) _peer="${_peer#*:ffff:}"; _peer="${_peer#*:FFFF:}" ;;
	esac
	if [ -z "$_peer" ] && [ -n "$ROOT" ]; then
		: # unit-test invocation without REMOTE_ADDR
	elif [ "$_peer" = "127.0.0.1" ] || [ "$_peer" = "::1" ]; then
		: # local loopback allowed
	elif [ -n "$_m_ip" ] && [ "$_peer" = "$_m_ip" ]; then
		: # managing NVR IP allowed
	else
		send_json '{"ok":false,"error":"managed_by_nvr","msg":"Camera is managed by NVR - access restricted to NVR IP"}' "403 Forbidden"
	fi
fi

check_http_basic_auth

# Enforce CSRF protection on every non-GET/HEAD request:
# Accept non-simple custom header (`X-CCTV-Request: 1` or `X-API-Key: cctv-csrf-1`,
# both exported by uhttpd and blocked from cross-origin HTML forms/simple requests)
# OR browser-enforced same-origin `Origin` matching scheme + `Host`.
if [ "$METHOD" != "GET" ] && [ "$METHOD" != "HEAD" ]; then
	_csrf_ok=0
	[ "${HTTP_X_CCTV_REQUEST:-}" = "1" ] && _csrf_ok=1
	[ "${HTTP_X_API_KEY:-}" = "cctv-csrf-1" ] && _csrf_ok=1
	if [ "$_csrf_ok" -eq 0 ] && [ -n "${HTTP_ORIGIN:-}" ] && [ -n "${HTTP_HOST:-}" ]; then
		_exp_scheme="http"
		case "${HTTPS:-}" in 1|on|ON|true) _exp_scheme="https" ;; esac
		[ "$HTTP_ORIGIN" = "${_exp_scheme}://${HTTP_HOST}" ] && _csrf_ok=1
	fi
	if [ "$_csrf_ok" -eq 0 ]; then
		send_err "csrf_header_required" "403 Forbidden"
	fi
fi

# Dedicated raw binary upload route (up to 16 MiB) handled before 16 KiB form body cap
if [ "$PATH_ONLY" = "/api/ota/upload" ]; then
	[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
	[ -x "$APPFLASH" ] || send_err "appflash_unavailable" "500 Internal Server Error"
	CLEN="${CONTENT_LENGTH:-0}"
	case "$CLEN" in
		''|*[!0-9]*) CLEN=0 ;;
	esac
	if [ "$CLEN" -le 4096 ]; then
		send_err "invalid_image_size" "400 Bad Request"
	fi
	if [ "$CLEN" -gt 16777216 ]; then
		send_err "payload_too_large" "413 Payload Too Large"
	fi
	mkdir -p "${ROOT}/tmp"
	if [ -f "${ROOT}/tmp/appflash/running" ]; then
		send_err "flash_in_progress" "409 Conflict"
	fi
	if [ -r "${ROOT}/tmp/appflash.lock/pid" ]; then
		_fp=""
		IFS= read -r _fp < "${ROOT}/tmp/appflash.lock/pid" 2>/dev/null || true
		if [ -n "$_fp" ] && kill -0 "$_fp" 2>/dev/null; then
			send_err "flash_in_progress" "409 Conflict"
		fi
	fi
	up_lock="${ROOT}/tmp/ota-upload.lock"
	if ! mkdir "$up_lock" 2>/dev/null; then
		usleep 200000 2>/dev/null || sleep 1
		_lp=""
		[ -r "$up_lock/pid" ] && IFS= read -r _lp < "$up_lock/pid" 2>/dev/null || true
		if [ -n "$_lp" ] && kill -0 "$_lp" 2>/dev/null; then
			send_err "upload_in_progress" "409 Conflict"
		fi
		rm -rf "$up_lock"
		mkdir "$up_lock" 2>/dev/null || send_err "upload_in_progress" "409 Conflict"
	fi
	printf '%s\n' "$$" > "$up_lock/pid"
	up_tmp="${ROOT}/tmp/ota-upload.bin.part.$$"
	up_dst="${ROOT}/tmp/ota-upload.bin"
	trap 'rm -f "$up_tmp"; rm -rf "$up_lock"' EXIT HUP INT TERM PIPE
	_need_kb=$(( (CLEN + 1023) / 1024 + 1024 ))
	_avail_kb=$(df_avail_kb "${ROOT}/tmp")
	case "$_avail_kb" in
		''|*[!0-9]*) ;;
		*) [ "$_avail_kb" -lt "$_need_kb" ] && send_err "insufficient_space" "507 Insufficient Storage" ;;
	esac
	head -c "$CLEN" > "$up_tmp" 2>/dev/null || send_err "upload_read_failed" "500 Internal Server Error"
	_actual=$(wc -c < "$up_tmp" 2>/dev/null | tr -d ' \t\r\n')
	if [ "$_actual" != "$CLEN" ]; then
		send_err "upload_truncated" "400 Bad Request"
	fi
	mv -f "$up_tmp" "$up_dst" || send_err "upload_write_failed" "500 Internal Server Error"
	out=$("$APPFLASH" verify "$up_dst" 2>/dev/null) || {
		rm -f "$up_dst"
		rm -rf "$up_lock"
		trap - EXIT HUP INT TERM PIPE
		[ -n "$out" ] && send_json "$out" "400 Bad Request"
		send_err "invalid_firmware_image"
	}
	rm -rf "$up_lock"
	trap - EXIT HUP INT TERM PIPE
	send_json "$out"
fi

# Dedicated raw .mars AI model upload route (up to 4 MiB) handled before 16 KiB form body cap
if [ "$PATH_ONLY" = "/api/ai/model" ]; then
	[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
	CLEN="${CONTENT_LENGTH:-0}"
	case "$CLEN" in
		''|*[!0-9]*) CLEN=0 ;;
	esac
	if [ "$CLEN" -lt 1024 ]; then
		send_err "invalid_model_size" "400 Bad Request"
	fi
	if [ "$CLEN" -gt 4194304 ]; then
		send_err "payload_too_large" "413 Payload Too Large"
	fi
	mkdir -p "${ROOT}/etc/models" "${ROOT}/tmp"
	m_lock="${ROOT}/tmp/ai-model.lock"
	if ! mkdir "$m_lock" 2>/dev/null; then
		usleep 200000 2>/dev/null || sleep 1
		_lp=""
		[ -r "$m_lock/pid" ] && IFS= read -r _lp < "$m_lock/pid" 2>/dev/null || true
		if [ -n "$_lp" ] && kill -0 "$_lp" 2>/dev/null; then
			send_err "upload_in_progress" "409 Conflict"
		fi
		rm -rf "$m_lock"
		mkdir "$m_lock" 2>/dev/null || send_err "upload_in_progress" "409 Conflict"
	fi
	printf '%s\n' "$$" > "$m_lock/pid"
	m_tmp="${ROOT}/etc/models/tinydet.mars.part.$$"
	m_dst="${ROOT}/etc/models/tinydet.mars"
	trap 'rm -f "$m_tmp"; rm -rf "$m_lock"' EXIT HUP INT TERM PIPE
	_need_kb=$(( (CLEN + 1023) / 1024 + 256 ))
	_avail_kb=$(df_avail_kb "${ROOT}/etc/models")
	case "$_avail_kb" in
		''|*[!0-9]*) ;;
		*) [ "$_avail_kb" -lt "$_need_kb" ] && send_err "insufficient_space" "507 Insufficient Storage" ;;
	esac
	head -c "$CLEN" > "$m_tmp" 2>/dev/null || send_err "upload_read_failed" "500 Internal Server Error"
	_actual=$(wc -c < "$m_tmp" 2>/dev/null | tr -d ' \t\r\n')
	if [ "$_actual" != "$CLEN" ]; then
		send_err "upload_truncated" "400 Bad Request"
	fi
	magic="$(head -c 4 "$m_tmp" 2>/dev/null || true)"
	if [ "$magic" != "MARS" ]; then
		send_err "invalid_mars_magic" "400 Bad Request"
	fi
	mv -f "$m_tmp" "$m_dst" || send_err "upload_write_failed" "500 Internal Server Error"
	rm -rf "$m_lock"
	trap - EXIT HUP INT TERM PIPE
	if [ -x "$AI_CTL" ]; then
		CCTV_TEST_ROOT="$ROOT" "$AI_CTL" restart >/dev/null 2>&1 || true
		out=$(CCTV_TEST_ROOT="$ROOT" "$AI_CTL" status 2>/dev/null) && send_json "$out"
	fi
	send_json "{\"ok\":true,\"model_installed\":true,\"model_name\":\"tinydet.mars\",\"size\":$CLEN}"
fi

# Dedicated Two-Way Speaking route (GET status + POST raw 16 kHz mono s16le PCM up to 256 KiB or ?action=stop)
if [ "$PATH_ONLY" = "/api/talk" ]; then
	TALK_FIFO="${WYZE_TALK_FIFO:-${ROOT}/run/prudynt/audio_out}"
	TALK_CTRL="${WYZE_TALK_CTRL:-${ROOT}/run/prudynt/audio_out_ctrl}"
	TALK_DIR="${ROOT}/tmp"
	t_qs="${QUERY_STRING:-}"
	[ -z "$t_qs" ] && [ "$URI" != "$PATH_ONLY" ] && t_qs="${URI#*\?}"
	if [ "$METHOD" = "GET" ]; then
		t_ready="false"
		if [ -p "$TALK_FIFO" ] || [ -f "$TALK_FIFO" ]; then
			t_ready="true"
		fi
		send_json "{\"ok\":true,\"ready\":$t_ready,\"rate\":16000,\"channels\":1,\"format\":\"pcm_s16le\"}"
	fi
	[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
	case "$t_qs" in
		*action=stop*)
			if [ -p "$TALK_CTRL" ]; then
				timeout 2 sh -c 'printf "STOP\n" > "$1"' _ "$TALK_CTRL" 2>/dev/null || true
			elif [ -f "$TALK_CTRL" ]; then
				printf 'STOP\n' >> "$TALK_CTRL" 2>/dev/null || true
			fi
			rm -f "${TALK_DIR}"/talk_*.pcm "${TALK_DIR}/talk.seq" 2>/dev/null || true
			send_json '{"ok":true,"action":"stop"}'
			;;
	esac
	CLEN="${CONTENT_LENGTH:-0}"
	case "$CLEN" in
		''|*[!0-9]*) CLEN=0 ;;
	esac
	if [ "$CLEN" -lt 2 ]; then
		send_err "invalid_audio_size" "400 Bad Request"
	fi
	if [ "$CLEN" -gt 262144 ]; then
		send_err "payload_too_large" "413 Payload Too Large"
	fi
	t_rate="16000"
	case "$t_qs" in
		*rate=*)
			t_r="${t_qs#*rate=}"
			t_r="${t_r%%&*}"
			case "$t_r" in
				''|*[!0-9]*) ;;
				*) [ "$t_r" -ge 8000 ] && [ "$t_r" -le 48000 ] && t_rate="$t_r" ;;
			esac
			;;
	esac
	t_app="1"
	case "$t_qs" in
		*append=0*) t_app="0" ;;
	esac
	if [ ! -p "$TALK_FIFO" ] && [ ! -f "$TALK_FIFO" ]; then
		send_err "audio_output_unavailable" "503 Service Unavailable"
	fi
	mkdir -p "$TALK_DIR"
	t_seq=0
	_tlock="${TALK_DIR}/talk.lock"
	_ti=0
	while ! mkdir "$_tlock" 2>/dev/null; do
		[ "$_ti" -ge 10 ] && break
		usleep 20000 2>/dev/null || sleep 1
		_ti=$((_ti + 1))
	done
	[ -r "${TALK_DIR}/talk.seq" ] && IFS= read -r t_seq < "${TALK_DIR}/talk.seq" 2>/dev/null || t_seq=0
	case "$t_seq" in ''|*[!0-9]*) t_seq=0 ;; esac
	t_seq=$((t_seq + 1))
	printf '%s\n' "$t_seq" > "${TALK_DIR}/talk.seq.tmp.$$" 2>/dev/null && mv -f "${TALK_DIR}/talk.seq.tmp.$$" "${TALK_DIR}/talk.seq" 2>/dev/null || true
	rmdir "$_tlock" 2>/dev/null || true
	t_seq_pad=$(printf '%09d' "$t_seq")
	t_file="${TALK_DIR}/talk_${t_seq_pad}_$$.pcm"
	trap 'rm -f "$t_file"' HUP INT TERM PIPE
	head -c "$CLEN" > "$t_file" 2>/dev/null || {
		rm -f "$t_file"
		send_err "audio_read_failed" "500 Internal Server Error"
	}
	t_actual=$(wc -c < "$t_file" 2>/dev/null | tr -d ' \t\r\n')
	if [ "$t_actual" != "$CLEN" ]; then
		rm -f "$t_file"
		send_err "audio_truncated" "400 Bad Request"
	fi
	# Keep at most 8 newest chunk files by deterministic sequence order (not 1-sec mtime)
	t_cnt=$(ls -1 "${TALK_DIR}"/talk_*.pcm 2>/dev/null | wc -l | tr -d ' ')
	if [ "$t_cnt" -gt 8 ]; then
		t_drop=$((t_cnt - 8))
		ls -1 "${TALK_DIR}"/talk_*.pcm 2>/dev/null | head -n "$t_drop" | while IFS= read -r _tf; do
			[ "$_tf" != "$t_file" ] && rm -f "$_tf" 2>/dev/null || true
		done
	fi
	t_url="$t_file"
	[ -n "$ROOT" ] && t_url="${t_file#"$ROOT"}"
	t_cmd="PLAY url=${t_url} format=pcm rate=${t_rate} append=${t_app}"
	if [ -p "$TALK_FIFO" ]; then
		timeout 2 sh -c 'printf "%s\n" "$1" > "$2"' _ "$t_cmd" "$TALK_FIFO" 2>/dev/null || {
			rm -f "$t_file"
			send_err "audio_fifo_timeout" "504 Gateway Timeout"
		}
	else
		printf '%s\n' "$t_cmd" >> "$TALK_FIFO" 2>/dev/null || {
			rm -f "$t_file"
			send_err "audio_fifo_write_failed" "500 Internal Server Error"
		}
	fi
	trap - HUP INT TERM PIPE
	send_json "{\"ok\":true,\"bytes\":$CLEN,\"rate\":$t_rate,\"queued\":true}"
fi

# Read bounded POST/DELETE body (max 16 KiB)
BODY=""
if [ "$METHOD" != "GET" ] && [ "$METHOD" != "HEAD" ]; then
	CLEN="${CONTENT_LENGTH:-0}"
	case "$CLEN" in
		''|*[!0-9]*) CLEN=0 ;;
	esac
	if [ "$CLEN" -gt 16384 ]; then
		send_err "payload_too_large" "413 Payload Too Large"
	fi
	if [ "$CLEN" -gt 0 ]; then
		BODY=$(head -c "$CLEN" 2>/dev/null || true)
	fi
fi

# Check whether a form key is present (even if empty), with URL-decoded key matching
form_has() {
	printf '%s' "$BODY" | awk -v k="$1" '
	function hex2dec(h,   i,c,v) {
		v = 0; h = tolower(h);
		for (i = 1; i <= length(h); i++) {
			c = substr(h, i, 1);
			v = v * 16 + index("0123456789abcdef", c) - 1;
		}
		return v;
	}
	function urldecode(s,   out,i,ch,hx) {
		gsub(/\+/, " ", s);
		out = "";
		for (i = 1; i <= length(s); i++) {
			ch = substr(s, i, 1);
			if (ch == "%" && i + 2 <= length(s)) {
				hx = substr(s, i + 1, 2);
				if (hx ~ /^[0-9a-fA-F][0-9a-fA-F]$/) {
					out = out sprintf("%c", hex2dec(hx));
					i += 2;
					continue;
				}
			}
			out = out ch;
		}
		return out;
	}
	BEGIN { RS="&"; found=0 }
	{
		idx = index($0, "=")
		if (idx > 0 && urldecode(substr($0, 1, idx - 1)) == k) { found=1; exit }
	}
	END { exit (found ? 0 : 1) }
	'
}

# Safe POSIX awk form-urlencoded key lookup (no eval)
form_get() {
	printf '%s' "$BODY" | awk -v k="$1" '
	function hex2dec(h,   i,c,v) {
		v = 0; h = tolower(h);
		for (i = 1; i <= length(h); i++) {
			c = substr(h, i, 1);
			v = v * 16 + index("0123456789abcdef", c) - 1;
		}
		return v;
	}
	function urldecode(s,   out,i,ch,hx) {
		gsub(/\+/, " ", s);
		out = "";
		for (i = 1; i <= length(s); i++) {
			ch = substr(s, i, 1);
			if (ch == "%" && i + 2 <= length(s)) {
				hx = substr(s, i + 1, 2);
				if (hx ~ /^[0-9a-fA-F][0-9a-fA-F]$/) {
					out = out sprintf("%c", hex2dec(hx));
					i += 2;
					continue;
				}
			}
			out = out ch;
		}
		return out;
	}
	BEGIN { RS="&" }
	{
		idx = index($0, "=");
		if (idx > 0) {
			key = urldecode(substr($0, 1, idx - 1));
			val = urldecode(substr($0, idx + 1));
			if (key == k) { printf "%s", val; exit }
		}
	}'
}

pw_is_set() {
	[ -f "$PW_MARKER" ] || auth_is_enabled
}

require_pw_for_fusscam() {
	if ! pw_is_set; then
		send_json '{"ok":false,"error":"admin_password_required","msg":"Set an admin password before enabling or pairing Fuss-Cam Cloud."}' "403 Forbidden"
	fi
}

valid_user_str() {
	case "$1" in
		''|-*|*[!A-Za-z0-9._-]*) return 1 ;;
	esac
	[ "${#1}" -ge 1 ] && [ "${#1}" -le 32 ]
}

valid_path_str() {
	case "$1" in
		''|-*|/*|*/|*'..'*|*[!A-Za-z0-9._/-]*) return 1 ;;
	esac
	[ "${#1}" -ge 1 ] && [ "${#1}" -le 32 ]
}

valid_ntp_host() {
	has_cntrl "$1" && return 1
	case "$1" in
		''|.*|-*|*.|*-|*'..'*|*[!A-Za-z0-9.-]*) return 1 ;;
	esac
	[ "${#1}" -ge 1 ] && [ "${#1}" -le 128 ]
}

valid_tz_name() {
	has_cntrl "$1" && return 1
	case "$1" in
		''|.*|-*|/*|*'..'*|*[!A-Za-z0-9_+./-]*) return 1 ;;
	esac
	[ "${#1}" -ge 1 ] && [ "${#1}" -le 64 ]
}

valid_tz_posix() {
	has_cntrl "$1" && return 1
	[ "${#1}" -ge 1 ] && [ "${#1}" -le 64 ] || return 1
	printf '%s' "$1" | awk '/^[A-Za-z0-9:+<>.,\/-]+$/ { ok=1 } END { exit (ok ? 0 : 1) }'
}

valid_image_name() {
	[ "$1" = "auto" ] && return 0
	has_cntrl "$1" && return 1
	case "$1" in
		''|-*|*/*|*'..'*|*[!A-Za-z0-9._-]*) return 1 ;;
	esac
	[ "${#1}" -le 128 ]
}

valid_threshold() {
	has_cntrl "$1" && return 1
	printf '%s' "$1" | awk '/^(0\.[0-9]{1,4}|1(\.0{1,4})?)$/ { if ($0 + 0 > 0 && $0 + 0 <= 1) ok=1 } END { exit (ok ? 0 : 1) }'
}

valid_ip_strict() {
	_vip="$1"
	[ -n "$_vip" ] || return 1
	case "$_vip" in
		*:*)
			# IPv6 hex + colons (bounded)
			case "$_vip" in *[!0-9a-fA-F:]*) return 1 ;; esac
			[ "${#_vip}" -ge 2 ] && [ "${#_vip}" -le 45 ]
			return $?
			;;
	esac
	printf '%s' "$_vip" | awk -F. 'NF==4 {
		for (i=1; i<=4; i++) {
			if ($i !~ /^(0|[1-9][0-9]{0,2})$/ || ($i + 0) > 255) exit 1
		}
		ok = 1
	} END { exit (ok ? 0 : 1) }'
}

apply_ntp_server() {
	_ns="$1"
	[ -n "$_ns" ] || return 0
	conf_set "$UI_CONF" "ntp" "$_ns"
	if [ -z "$ROOT" ]; then
		if command -v timectl >/dev/null 2>&1; then
			timectl set-ntp --source user "$_ns" </dev/null >/dev/null 2>&1 || true
		else
			printf 'server %s iburst\n' "$_ns" > /tmp/ntp.conf 2>/dev/null || true
		fi
		( [ -x /etc/init.d/S49ntpd ] && /etc/init.d/S49ntpd restart >/dev/null 2>&1 || true; command -v timectl >/dev/null 2>&1 && timectl sync >/dev/null 2>&1 || true ) </dev/null >/dev/null 2>&1 &
	fi
}

apply_tz_posix() {
	_tp="$1"
	[ -n "$_tp" ] || return 0
	conf_set "$UI_CONF" "tz" "$_tp"
	mkdir -p "${ROOT}/etc"
	if [ -z "$ROOT" ] && command -v timectl >/dev/null 2>&1; then
		timectl set-timezone-custom Custom "$_tp" </dev/null >/dev/null 2>&1 || true
	fi
	( umask 022; printf '%s\n' "$_tp" > "${ROOT}/etc/TZ" 2>/dev/null || true )
}

spawn_bg_service() {
	if command -v setsid >/dev/null 2>&1; then
		setsid sh -c 'sleep 1; "$1" restart >/dev/null 2>&1' _ "$1" </dev/null >/dev/null 2>&1 &
	else
		( sleep 1; "$1" restart >/dev/null 2>&1 ) </dev/null >/dev/null 2>&1 &
	fi
}

sanitize_hostname() {
	printf '%s' "$1" | tr ' ' '-' | tr -cd 'A-Za-z0-9.-' | sed 's/^[.-]*//;s/[.-]*$//' | cut -c1-63
}

jct_set_str() {
	_jf="$1"; _jk="$2"; _jv="$3"
	[ -z "$ROOT" ] && command -v jct >/dev/null 2>&1 || return 0
	_jfrag="/tmp/jct_frag.$$"
	_jsec="${_jk%%.*}"; _jleaf="${_jk#*.}"
	(
		umask 077
		if [ "$_jsec" != "$_jk" ]; then
			printf '{"%s":{"%s":"%s"}}\n' "$_jsec" "$_jleaf" "$(json_esc "$_jv")" > "$_jfrag"
		else
			printf '{"%s":"%s"}\n' "$_jk" "$(json_esc "$_jv")" > "$_jfrag"
		fi
	)
	jct "$_jf" import "$_jfrag" >/dev/null 2>&1 || true
	rm -f "$_jfrag"
}

prudynt_set_str() {
	_pk="$1"; _pv="$2"
	[ -z "$ROOT" ] || return 0
	if command -v jct >/dev/null 2>&1 && command -v prudynt-config >/dev/null 2>&1; then
		[ -s /etc/prudynt.user.json ] || printf '{}\n' > /etc/prudynt.user.json
		jct_set_str /etc/prudynt.user.json "$_pk" "$_pv"
		prudynt-config refresh >/dev/null 2>&1 || true
	elif command -v prudynt-config >/dev/null 2>&1; then
		prudynt-config set "$_pk" "$_pv" >/dev/null 2>&1 || true
	fi
}

sync_onvif_urls() {
	_port="$1"; _c0="$2"; _c1="$3"
	if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1 && [ -f "$ONVIF_JSON" ]; then
		jct "$ONVIF_JSON" set profiles.stream0.url "rtsp://%s:${_port}/${_c0}" >/dev/null 2>&1 || true
		jct "$ONVIF_JSON" set profiles.stream1.url "rtsp://%s:${_port}/${_c1}" >/dev/null 2>&1 || true
		jct "$ONVIF_JSON" set profiles.stream0.snapurl "http://%s/api/snapshot.jpg" >/dev/null 2>&1 || true
		jct "$ONVIF_JSON" set profiles.stream1.snapurl "http://%s/api/snapshot.jpg" >/dev/null 2>&1 || true
		jct "$ONVIF_JSON" set ptz.enable 0 >/dev/null 2>&1 || true
	fi
}

apply_admin_auth() {
	_au="$1"; _ap="$2"; _sync="${3:-1}"; _skip_uhttpd="${4:-0}"; _enable_ssh="${5:-1}"
	mkdir -p "$(dirname "$PW_MARKER")" "$(dirname "$AUTH_CONF")"
	_salt=""
	if [ -r /dev/urandom ]; then
		_salt=$(head -c 8 /dev/urandom 2>/dev/null | hexdump -v -e '1/1 "%02x"' 2>/dev/null || true)
	fi
	[ -n "$_salt" ] || _salt="$(date +%s 2>/dev/null || echo 1700000000)$$"
	_sha=$(printf '%s:%s' "$_salt" "$_ap" | sha256sum 2>/dev/null | awk '{print $1}')
	_atmp="${AUTH_CONF}.tmp.$$"
	(
		umask 077
		cat > "$_atmp" <<EOF
auth_enabled=1
admin_user=${_au}
admin_salt=${_salt}
admin_sha256=${_sha}
sync_rtsp_onvif=${_sync}
EOF
	) || { rm -f "$_atmp"; return 1; }
	chmod 0600 "$_atmp" 2>/dev/null || true
	mv -f "$_atmp" "$AUTH_CONF" || { rm -f "$_atmp"; return 1; }
	printf '1\n' > "$PW_MARKER" || return 1
	# Write uhttpd /etc/httpd.conf protecting static UI/docs/runtime-config while keeping /api/* (api.cgi Basic Auth + ?token= snapshot), /onvif/* and /ca.crt unblocked
	_crypt=""
	if [ -z "$ROOT" ] && command -v mkpasswd >/dev/null 2>&1; then
		_crypt=$(printf '%s\n' "$_ap" | mkpasswd -m sha512 2>/dev/null || true)
	fi
	if [ -n "$_crypt" ]; then
		_htmp="${HTTPD_CONF}.tmp.$$"
		(
			umask 077
			{
				is_managed || printf '/index.html:%s:%s\n' "$_au" "$_crypt"
				printf '/docs.html:%s:%s\n' "$_au" "$_crypt"
				printf '/setup.html:%s:%s\n' "$_au" "$_crypt"
				printf '/openapi.json:%s:%s\n' "$_au" "$_crypt"
				printf '/a/runtime-config.js:%s:%s\n' "$_au" "$_crypt"
			} > "$_htmp"
		) || { rm -f "$_htmp"; return 1; }
		chmod 0600 "$_htmp" 2>/dev/null || true
		mv -f "$_htmp" "$HTTPD_CONF" || { rm -f "$_htmp"; return 1; }
	fi
	if [ -z "$ROOT" ] && command -v chpasswd >/dev/null 2>&1; then
		printf 'root:%s\n' "$_ap" | chpasswd -c sha512 >/dev/null 2>&1 || true
	fi
	if [ -x "$SSH_CTL" ]; then
		if [ "$_enable_ssh" = "1" ] && ! is_managed; then
			"$SSH_CTL" on >/dev/null 2>&1 || true
		else
			"$SSH_CTL" off >/dev/null 2>&1 || true
		fi
	fi
	_prudynt_dirty=0
	if [ -z "$ROOT" ] && command -v prudynt-config >/dev/null 2>&1; then
		prudynt_set_str http.username "$_au"
		prudynt_set_str http.password "$_ap"
		_prudynt_dirty=1
	fi
	if [ "$_sync" = "1" ]; then
		conf_set "$UI_CONF" "rtsp_auth_required" "1"
		conf_set "$UI_CONF" "rtsp_user" "$_au"
		conf_set "$UI_CONF" "rtsp_pass_set" "1"
		conf_set "$UI_CONF" "onvif_sync_rtsp" "1"
		conf_set "$UI_CONF" "onvif_auth_required" "1"
		conf_set "$UI_CONF" "onvif_user" ""
		conf_set "$UI_CONF" "onvif_pass_set" "0"
		if [ -z "$ROOT" ] && command -v prudynt-config >/dev/null 2>&1; then
			prudynt-config set rtsp.auth_required true >/dev/null 2>&1 || true
			prudynt_set_str rtsp.username "$_au"
			prudynt_set_str rtsp.password "$_ap"
			_prudynt_dirty=1
		fi
		if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1 && [ -f "$ONVIF_JSON" ]; then
			jct "$ONVIF_JSON" set server.username "" >/dev/null 2>&1 || true
			jct "$ONVIF_JSON" set server.password "" >/dev/null 2>&1 || true
			jct "$ONVIF_JSON" set server.auth_required true >/dev/null 2>&1 || true
		fi
	fi
	if [ "$_prudynt_dirty" = "1" ] && [ -x /etc/init.d/S31prudynt ]; then
		spawn_bg_service /etc/init.d/S31prudynt
	fi
	if [ -z "$ROOT" ] && [ "$_skip_uhttpd" != "1" ] && [ -x /etc/init.d/S60uhttpd ]; then
		spawn_bg_service /etc/init.d/S60uhttpd
	fi
	return 0
}

clear_admin_auth() {
	_force_sync="${1:-0}"
	_was_sync=$(conf_get "$AUTH_CONF" "sync_rtsp_onvif" "1")
	rm -f "$AUTH_CONF" "$HTTPD_CONF" "$PW_MARKER"
	if [ -f "$FL_CONF" ]; then
		conf_set "$FL_CONF" "enabled" "0" || true
	fi
	if [ -z "$ROOT" ] && [ -x /etc/init.d/S99fusslink ]; then
		/etc/init.d/S99fusslink stop >/dev/null 2>&1 || true
	fi
	if [ -x "$SSH_CTL" ]; then
		"$SSH_CTL" off >/dev/null 2>&1 || true
	fi
	if [ -z "$ROOT" ] && [ -r /rom/etc/shadow ]; then
		cp -f /rom/etc/shadow /etc/shadow 2>/dev/null || true
		chmod 0600 /etc/shadow 2>/dev/null || true
	fi
	if [ "$_was_sync" = "1" ] || [ "$_force_sync" = "1" ]; then
		conf_set "$UI_CONF" "rtsp_auth_required" "0"
		conf_set "$UI_CONF" "rtsp_pass_set" "0"
		conf_set "$UI_CONF" "onvif_sync_rtsp" "1"
		conf_set "$UI_CONF" "onvif_auth_required" "0"
		conf_set "$UI_CONF" "onvif_user" ""
		conf_set "$UI_CONF" "onvif_pass_set" "0"
		if [ -z "$ROOT" ] && command -v prudynt-config >/dev/null 2>&1; then
			prudynt-config set rtsp.auth_required false >/dev/null 2>&1 || true
			prudynt_set_str http.password ""
			prudynt_set_str rtsp.password ""
			if [ -x /etc/init.d/S31prudynt ]; then
				spawn_bg_service /etc/init.d/S31prudynt
			fi
		fi
		if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1 && [ -f "$ONVIF_JSON" ]; then
			jct "$ONVIF_JSON" set server.auth_required false >/dev/null 2>&1 || true
			jct "$ONVIF_JSON" set server.username "" >/dev/null 2>&1 || true
			jct "$ONVIF_JSON" set server.password "" >/dev/null 2>&1 || true
		fi
	fi
	if [ -z "$ROOT" ] && [ -x /etc/init.d/S60uhttpd ]; then
		spawn_bg_service /etc/init.d/S60uhttpd
	fi
}

sync_osd_config() {
	_oe="$1"
	_ol="$2"
	_oe_bool="true"
	[ "$_oe" = "0" ] || [ "$_oe" = "false" ] && _oe_bool="false"
	_fmt="%F %T"
	if [ -n "$_ol" ]; then
		# Escape literal '%' as '%%' so strftime renders user labels verbatim
		_ol_esc=$(printf '%s' "$_ol" | sed 's/%/%%/g')
		_fmt="${_ol_esc} %F %T"
	fi
	if [ -z "$ROOT" ]; then
		if command -v prudynt-config >/dev/null 2>&1; then
			prudynt-config set osd.burnin.enabled "$_oe_bool" >/dev/null 2>&1 || true
			prudynt-config set osd.burnin.format "$_fmt" >/dev/null 2>&1 || true
		elif command -v jct >/dev/null 2>&1 && [ -f "$PRUDYNT_JSON" ]; then
			jct "$PRUDYNT_JSON" set osd.burnin.enabled "$_oe_bool" >/dev/null 2>&1 || true
			jct "$PRUDYNT_JSON" set osd.burnin.format "$_fmt" >/dev/null 2>&1 || true
		fi
		if command -v prudyntctl >/dev/null 2>&1; then
			printf '{"osd":{"burnin":{"enabled":%s,"format":"%s"}}}\n' "$_oe_bool" "$(json_esc "$_fmt")" | prudyntctl json - >/dev/null 2>&1 || true
		fi
	elif [ -n "${WYZE_PRUDYNTCTL:-}" ] && [ -x "$WYZE_PRUDYNTCTL" ]; then
		printf '{"osd":{"burnin":{"enabled":%s,"format":"%s"}}}\n' "$_oe_bool" "$(json_esc "$_fmt")" | "$WYZE_PRUDYNTCTL" json - >/dev/null 2>&1 || true
	fi
}

case "$PATH_ONLY" in
	/api/status)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		name=$(conf_get "$UI_CONF" "name" "Wyze Bulb Cam")
		osd=$(conf_get "$UI_CONF" "osd_label" "")
		osd_en=$(conf_get "$UI_CONF" "osd_enabled" "1")
		hflip=$(conf_get "$UI_CONF" "hflip" "0")
		vflip=$(conf_get "$UI_CONF" "vflip" "0")
		pw_set="false"; pw_is_set && pw_set="true"
		auth_en="false"; auth_is_enabled && auth_en="true"
		admin_u=$(conf_get "$AUTH_CONF" "admin_user" "admin")
		r_user=$(conf_get "$UI_CONF" "rtsp_user" "admin")
		r_port=$(conf_get "$UI_CONF" "rtsp_port" "554")
		r_auth=$(conf_get "$UI_CONF" "rtsp_auth_required" "0")
		r_c0=$(conf_get "$UI_CONF" "rtsp_ch0" "ch0")
		r_c1=$(conf_get "$UI_CONF" "rtsp_ch1" "ch1")
		if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1; then
			for _pc in /run/prudynt.json /etc/prudynt.json; do
				[ -r "$_pc" ] || continue
				_v=$(jct "$_pc" get rtsp.username 2>/dev/null | tr -d '"\r\n' || true); [ -n "$_v" ] && r_user="$_v"
				_v=$(jct "$_pc" get rtsp.port 2>/dev/null | tr -d '"\r\n' || true); case "$_v" in ''|*[!0-9]*) ;; *) r_port="$_v" ;; esac
				_v=$(jct "$_pc" get rtsp.auth_required 2>/dev/null | tr -d '"\r\n' || true); [ "$_v" = "false" ] && r_auth="0"; [ "$_v" = "true" ] && r_auth="1"
				_v=$(jct "$_pc" get stream0.rtsp_endpoint 2>/dev/null | tr -d '"\r\n' || true); [ -n "$_v" ] && r_c0="$_v"
				_v=$(jct "$_pc" get stream1.rtsp_endpoint 2>/dev/null | tr -d '"\r\n' || true); [ -n "$_v" ] && r_c1="$_v"
				_v=$(jct "$_pc" get osd.burnin.enabled 2>/dev/null | tr -d '"\r\n' || true); [ "$_v" = "false" ] && osd_en="0"; [ "$_v" = "true" ] && osd_en="1"
				break
			done
		fi
		o_en="true"; [ -f "$ONVIF_DISABLED" ] && o_en="false"
		fl_en="false"
		[ -f "$FL_CONF" ] && grep -q '^enabled=1$' "$FL_CONF" 2>/dev/null && fl_en="true"
		cam_ip=""
		if [ -z "$ROOT" ] && command -v ip >/dev/null 2>&1; then
			cam_ip=$(ip -4 -o addr show dev wlan0 2>/dev/null | awk '{sub(/\/.*/, "", $4); print $4; exit}')
		fi
		[ -n "$cam_ip" ] || cam_ip=$(conf_get "$UI_CONF" "ip" "")
		up=0
		[ -r /proc/uptime ] && up=$(awk '{printf "%d", $1}' /proc/uptime)
		send_json "{\"ok\":true,\"name\":\"$(json_esc "$name")\",\"osd_label\":\"$(json_esc "$osd")\",\"osd_enabled\":$([ "$osd_en" = "1" ] && echo true || echo false),\"hflip\":$([ "$hflip" = "1" ] && echo true || echo false),\"vflip\":$([ "$vflip" = "1" ] && echo true || echo false),\"device_class\":\"lightbulb\",\"platform\":\"wyze-bulbcam-t41nq\",\"firmware\":\"wyze-bulbcam-thingino v1.0\",\"ip\":\"$(json_esc "$cam_ip")\",\"admin_password_set\":$pw_set,\"auth_enabled\":$auth_en,\"admin_user\":\"$(json_esc "$admin_u")\",\"rtsp_user\":\"$(json_esc "$r_user")\",\"rtsp_port\":$r_port,\"rtsp_auth_required\":$([ "$r_auth" = "1" ] && echo true || echo false),\"rtsp_ch0\":\"$(json_esc "$r_c0")\",\"rtsp_ch1\":\"$(json_esc "$r_c1")\",\"onvif_enabled\":$o_en,\"fusslink_enabled\":$fl_en,\"uptime_sec\":$up}"
		;;

	/api/hw)
		if [ "$METHOD" = "GET" ]; then
			out=$("$BULBCTL" status 2>/dev/null) || send_err "bulbctl_unavailable" "500 Internal Server Error"
			send_json "$out"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		fl=$(form_get "floodlight")
		br=$(form_get "brightness")
		ir=$(form_get "ir_mode")
		led=$(form_get "front_led")
		sir=$(form_get "siren")
		dur=$(form_get "duration_sec")
		if [ -n "$fl" ]; then
			mode="off"; [ "$fl" = "1" ] || [ "$fl" = "true" ] || [ "$fl" = "on" ] && mode="on"
			if [ -n "$br" ]; then
				case "$br" in ''|*[!0-9]*) send_err "invalid_brightness" ;; esac
				"$BULBCTL" floodlight "$mode" --brightness "$br" >/dev/null 2>&1 || send_err "invalid_brightness"
			else
				"$BULBCTL" floodlight "$mode" >/dev/null 2>&1 || send_err "floodlight_failed"
			fi
		elif [ -n "$br" ]; then
			case "$br" in ''|*[!0-9]*) send_err "invalid_brightness" ;; esac
			cur_st=$("$BULBCTL" status 2>/dev/null || true)
			cur_mode="off"
			case "$cur_st" in *'"floodlight":true'*) cur_mode="on" ;; esac
			"$BULBCTL" floodlight "$cur_mode" --brightness "$br" >/dev/null 2>&1 || send_err "invalid_brightness"
		fi
		if [ -n "$ir" ]; then
			"$BULBCTL" ir "$ir" >/dev/null 2>&1 || send_err "invalid_ir_mode"
		fi
		if [ -n "$led" ]; then
			"$BULBCTL" led "$led" >/dev/null 2>&1 || send_err "invalid_front_led"
			if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1 && [ -f "$THINGINO_JSON" ]; then
				jct "$THINGINO_JSON" set bulb.front_led "$led" >/dev/null 2>&1 || true
			fi
		fi
		if [ -n "$sir" ]; then
			smode="off"; [ "$sir" = "1" ] || [ "$sir" = "true" ] || [ "$sir" = "on" ] && smode="on"
			[ -n "$dur" ] || dur="15"
			case "$dur" in ''|*[!0-9]*) send_err "invalid_duration" ;; esac
			"$BULBCTL" siren "$smode" --duration "$dur" >/dev/null 2>&1 || send_err "siren_failed"
		fi
		out=$("$BULBCTL" status 2>/dev/null) || send_err "bulbctl_unavailable" "500 Internal Server Error"
		send_json "$out"
		;;

	/api/config)
		if [ "$METHOD" = "GET" ]; then
			name=$(conf_get "$UI_CONF" "name" "Wyze Bulb Cam")
			osd=$(conf_get "$UI_CONF" "osd_label" "")
			osd_en=$(conf_get "$UI_CONF" "osd_enabled" "1")
			if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1; then
				for _pc in /run/prudynt.json /etc/prudynt.json; do
					[ -r "$_pc" ] || continue
					_v=$(jct "$_pc" get osd.burnin.enabled 2>/dev/null | tr -d '"\r\n' || true); [ "$_v" = "false" ] && osd_en="0"; [ "$_v" = "true" ] && osd_en="1"
					break
				done
			fi
			hflip=$(conf_get "$UI_CONF" "hflip" "0")
			vflip=$(conf_get "$UI_CONF" "vflip" "0")
			backend=$(conf_get "$UI_CONF" "bulb_backend" "pwm")
			pwm_ch=$(conf_get "$UI_CONF" "pwm_channel" "7")
			en_gpio=$(conf_get "$UI_CONF" "enable_gpio" "-1")
			dhcp=$(conf_get "$UI_CONF" "dhcp" "1")
			ip=$(conf_get "$UI_CONF" "ip" "")
			mask=$(conf_get "$UI_CONF" "mask" "255.255.255.0")
			gw=$(conf_get "$UI_CONF" "gw" "")
			dns=$(conf_get "$UI_CONF" "dns" "")
			c_ntp=$(conf_get "$UI_CONF" "ntp" "")
			if [ -z "$c_ntp" ] && [ -z "$ROOT" ]; then
				for _nf in /tmp/ntp.conf /etc/default/ntp.conf; do
					[ -r "$_nf" ] || continue
					c_ntp=$(awk '/^server[[:space:]]+/{print $2; exit}' "$_nf" 2>/dev/null || true)
					[ -n "$c_ntp" ] && break
				done
			fi
			[ -n "$c_ntp" ] || c_ntp="pool.ntp.org"
			c_tz=$(conf_get "$UI_CONF" "tz" "")
			[ -n "$c_tz" ] || [ ! -r "${ROOT}/etc/TZ" ] || c_tz=$(tr -d '\r\n' < "${ROOT}/etc/TZ" 2>/dev/null || true)
			[ -n "$c_tz" ] || c_tz="UTC0"
			c_led="true"
			c_fl="true"
			c_br="100"
			if [ -x "$BULBCTL" ]; then
				_bs=$("$BULBCTL" status 2>/dev/null || true)
				case "$_bs" in *'"front_led":"off"'*) c_led="false" ;; esac
				case "$_bs" in *'"floodlight":false'*) c_fl="false" ;; esac
				_brv=$(printf '%s' "$_bs" | sed -n 's/.*"brightness":\([0-9][0-9]*\).*/\1/p')
				[ -n "$_brv" ] && c_br="$_brv"
			fi
			send_json "{\"ok\":true,\"name\":\"$(json_esc "$name")\",\"osd_label\":\"$(json_esc "$osd")\",\"label\":\"$(json_esc "$osd")\",\"osd_enabled\":$([ "$osd_en" = "1" ] && echo true || echo false),\"hflip\":$([ "$hflip" = "1" ] && echo true || echo false),\"vflip\":$([ "$vflip" = "1" ] && echo true || echo false),\"bulb_backend\":\"$(json_esc "$backend")\",\"pwm_channel\":$pwm_ch,\"enable_gpio\":$en_gpio,\"dhcp\":$([ "$dhcp" = "1" ] && echo true || echo false),\"ip\":\"$(json_esc "$ip")\",\"mask\":\"$(json_esc "$mask")\",\"gw\":\"$(json_esc "$gw")\",\"dns\":\"$(json_esc "$dns")\",\"ntp\":\"$(json_esc "$c_ntp")\",\"tz\":\"$(json_esc "$c_tz")\",\"led\":$c_led,\"floodlight\":$c_fl,\"brightness\":$c_br}"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		# Validate ALL hardware/text inputs BEFORE mutating IPv4 settings
		bk=$(form_get "bulb_backend")
		if [ -n "$bk" ]; then
			case "$bk" in
				pwm|gpio|ttyS2) ;;
				*) send_err "invalid_backend" ;;
			esac
		fi
		pch=$(form_get "pwm_channel")
		if [ -n "$pch" ]; then
			case "$pch" in [0-7]) ;; *) send_err "invalid_pwm_channel" ;; esac
		fi
		eg=$(form_get "enable_gpio")
		if [ -n "$eg" ]; then
			case "$eg" in -1|[0-9]|[0-9][0-9]|1[0-1][0-9]|12[0-7]) ;; *) send_err "invalid_gpio" ;; esac
		fi
		nm=$(form_get "name")
		if [ -n "$nm" ]; then
			has_cntrl "$nm" && send_err "invalid_name"
			[ "${#nm}" -le 64 ] || send_err "invalid_name"
		fi
		osd_val=""
		osd_has_label=0
		if form_has "osd_label"; then
			osd_val=$(form_get "osd_label")
			osd_has_label=1
		elif form_has "label"; then
			osd_val=$(form_get "label")
			osd_has_label=1
		fi
		if [ "$osd_has_label" = "1" ]; then
			has_cntrl "$osd_val" && send_err "invalid_osd_label"
			[ "${#osd_val}" -le 32 ] || send_err "invalid_osd_label"
		fi
		osd_en_val=""
		if form_has "osd_enabled"; then
			_oe_raw=$(form_get "osd_enabled")
			[ "$_oe_raw" = "0" ] || [ "$_oe_raw" = "false" ] && osd_en_val="0" || osd_en_val="1"
		fi
		cfg_ntp=""
		if form_has "ntp"; then
			cfg_ntp=$(form_get "ntp")
			if [ -n "$cfg_ntp" ]; then
				valid_ntp_host "$cfg_ntp" || send_err "invalid_ntp"
			fi
		fi
		cfg_tz=""
		if form_has "tz"; then
			cfg_tz=$(form_get "tz")
			if [ -n "$cfg_tz" ]; then
				valid_tz_posix "$cfg_tz" || send_err "invalid_tz"
			fi
		fi
		cfg_led=""
		if form_has "led"; then
			_lv=$(form_get "led")
			case "$_lv" in
				0|false|off) cfg_led="off" ;;
				1|true|on|auto) cfg_led="auto" ;;
				blue|red|purple) cfg_led="$_lv" ;;
				*) send_err "invalid_led" ;;
			esac
		fi
		cfg_br=""
		if form_has "brightness"; then
			cfg_br=$(form_get "brightness")
			case "$cfg_br" in ''|*[!0-9]*) send_err "invalid_brightness" ;; esac
			[ "$cfg_br" -ge 1 ] && [ "$cfg_br" -le 100 ] || send_err "invalid_brightness"
		fi
		net_changed=0
		if form_has "dhcp" || form_has "ip" || form_has "mask" || form_has "gw" || form_has "dns"; then
			net_changed=1
			v_dhcp=$(form_get "dhcp"); [ -n "$v_dhcp" ] || v_dhcp=$(conf_get "$UI_CONF" "dhcp" "1")
			[ "$v_dhcp" = "0" ] || [ "$v_dhcp" = "false" ] && v_dhcp="0" || v_dhcp="1"
			v_ip=$(form_get "ip"); form_has "ip" || v_ip=$(conf_get "$UI_CONF" "ip" "")
			v_mask=$(form_get "mask"); [ -n "$v_mask" ] || v_mask=$(conf_get "$UI_CONF" "mask" "255.255.255.0")
			v_gw=$(form_get "gw"); form_has "gw" || v_gw=$(conf_get "$UI_CONF" "gw" "")
			v_dns=$(form_get "dns"); form_has "dns" || v_dns=$(conf_get "$UI_CONF" "dns" "")
			if [ -x "$WIFI_APPLY" ]; then
				net_out=$("$WIFI_APPLY" apply-ip "$v_dhcp" "$v_ip" "$v_mask" "$v_gw" "$v_dns" 2>/dev/null) || {
					[ -n "$net_out" ] && send_json "$net_out" "400 Bad Request"
					send_err "invalid_network_config"
				}
			fi
		fi
		if [ -n "$nm" ]; then
			conf_set "$UI_CONF" "name" "$nm"
			hn_clean=$(sanitize_hostname "$nm")
			if [ -z "$ROOT" ] && [ -n "$hn_clean" ]; then
				printf '%s\n' "$hn_clean" > /etc/hostname 2>/dev/null || true
				hostname "$hn_clean" 2>/dev/null || true
				sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$hn_clean/" /etc/hosts 2>/dev/null || true
			fi
		fi
		osd_changed=0
		if [ "$osd_has_label" = "1" ]; then
			conf_set "$UI_CONF" "osd_label" "$osd_val"
			osd_changed=1
		fi
		if form_has "osd_enabled"; then
			conf_set "$UI_CONF" "osd_enabled" "$osd_en_val"
			osd_changed=1
		fi
		if [ "$osd_changed" = "1" ]; then
			eff_oe=$(conf_get "$UI_CONF" "osd_enabled" "1")
			eff_ol=$(conf_get "$UI_CONF" "osd_label" "")
			sync_osd_config "$eff_oe" "$eff_ol"
		fi
		if form_has "ntp" && [ -n "$cfg_ntp" ]; then
			apply_ntp_server "$cfg_ntp"
		fi
		if form_has "tz" && [ -n "$cfg_tz" ]; then
			apply_tz_posix "$cfg_tz"
		fi
		if [ -n "$cfg_led" ] && [ -x "$BULBCTL" ]; then
			"$BULBCTL" led "$cfg_led" >/dev/null 2>&1 || true
			if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1 && [ -f "$THINGINO_JSON" ]; then
				jct "$THINGINO_JSON" set bulb.front_led "$cfg_led" >/dev/null 2>&1 || true
			fi
		fi
		if { form_has "floodlight" || [ -n "$cfg_br" ]; } && [ -x "$BULBCTL" ]; then
			if form_has "floodlight"; then
				_fv=$(form_get "floodlight")
				_fm="off"; [ "$_fv" = "1" ] || [ "$_fv" = "true" ] || [ "$_fv" = "on" ] && _fm="on"
			else
				_cur_st=$("$BULBCTL" status 2>/dev/null || true)
				_fm="off"; case "$_cur_st" in *'"floodlight":true'*) _fm="on" ;; esac
			fi
			if [ -n "$cfg_br" ]; then
				"$BULBCTL" floodlight "$_fm" --brightness "$cfg_br" >/dev/null 2>&1 || true
			else
				"$BULBCTL" floodlight "$_fm" >/dev/null 2>&1 || true
			fi
		fi
		if form_has "hflip"; then
			hf=$(form_get "hflip"); [ "$hf" = "1" ] || [ "$hf" = "true" ] && hf="1" || hf="0"
			hf_bool="false"; [ "$hf" = "1" ] && hf_bool="true"
			conf_set "$UI_CONF" "hflip" "$hf"
			if [ -z "$ROOT" ]; then
				command -v prudynt-config >/dev/null 2>&1 && prudynt-config set image.hflip "$hf_bool" >/dev/null 2>&1 || true
				command -v prudyntctl >/dev/null 2>&1 && printf '{"image":{"hflip":%s}}\n' "$hf_bool" | prudyntctl json - >/dev/null 2>&1 || true
			fi
		fi
		if form_has "vflip"; then
			vf=$(form_get "vflip"); [ "$vf" = "1" ] || [ "$vf" = "true" ] && vf="1" || vf="0"
			vf_bool="false"; [ "$vf" = "1" ] && vf_bool="true"
			conf_set "$UI_CONF" "vflip" "$vf"
			if [ -z "$ROOT" ]; then
				command -v prudynt-config >/dev/null 2>&1 && prudynt-config set image.vflip "$vf_bool" >/dev/null 2>&1 || true
				command -v prudyntctl >/dev/null 2>&1 && printf '{"image":{"vflip":%s}}\n' "$vf_bool" | prudyntctl json - >/dev/null 2>&1 || true
			fi
		fi
		if [ "$net_changed" = "1" ]; then
			conf_set "$UI_CONF" "dhcp" "$v_dhcp"
			conf_set "$UI_CONF" "ip" "$v_ip"
			conf_set "$UI_CONF" "mask" "$v_mask"
			conf_set "$UI_CONF" "gw" "$v_gw"
			conf_set "$UI_CONF" "dns" "$v_dns"
		fi
		[ -n "$bk" ] && conf_set "$UI_CONF" "bulb_backend" "$bk"
		[ -n "$pch" ] && conf_set "$UI_CONF" "pwm_channel" "$pch"
		[ -n "$eg" ] && conf_set "$UI_CONF" "enable_gpio" "$eg"
		if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1 && [ -f "$THINGINO_JSON" ]; then
			[ -n "$bk" ] && jct "$THINGINO_JSON" set bulb.backend "$bk" >/dev/null 2>&1 || true
			[ -n "$pch" ] && jct "$THINGINO_JSON" set bulb.pwm_channel "$pch" >/dev/null 2>&1 || true
			[ -n "$eg" ] && jct "$THINGINO_JSON" set bulb.enable_gpio "$eg" >/dev/null 2>&1 || true
		fi
		send_json '{"ok":true,"msg":"Configuration saved"}'
		;;

	/api/fusscam)
		require_pw_for_fusscam
		mkdir -p "$(dirname "$FL_CONF")" "$(dirname "$FL_STATUS")"
		if [ "$METHOD" = "GET" ]; then
			if [ -x "$FUSSLINK" ]; then
				out=$("$FUSSLINK" status --conf "$FL_CONF" --status "$FL_STATUS" --thingino-json "$THINGINO_JSON" 2>/dev/null) && send_json "$out"
			fi
			send_json '{"ok":true,"enabled":false,"state":"disabled","server":"https://fuss-cam.us","stream":"sd","label":"Wyze Bulb Cam"}'
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		act=$(form_get "action")
		[ -n "$act" ] || act="set"
		en=$(form_get "enabled")
		srv=$(form_get "server")
		lbl=$(form_get "label")
		str=$(form_get "stream")
		eff_srv="$srv"
		[ -n "$eff_srv" ] || eff_srv=$(conf_get "$FL_CONF" "server" "")
		custom_srv=""
		case "$eff_srv" in
			"" | "https://fuss-cam.us") ;;
			https://*) custom_srv="--allow-custom-server" ;;
		esac
		case "$act" in
			set)
				set -- set --conf "$FL_CONF" --status "$FL_STATUS" --thingino-json "$THINGINO_JSON"
				[ -n "$en" ] && set -- "$@" --enabled "$en"
				[ -n "$srv" ] && set -- "$@" --server "$srv"
				[ -n "$lbl" ] && set -- "$@" --label "$lbl"
				[ -n "$str" ] && set -- "$@" --stream "$str"
				[ -n "$custom_srv" ] && set -- "$@" "$custom_srv"
				out=$("$FUSSLINK" "$@" 2>/dev/null) || {
					[ -n "$out" ] && send_json "$out" "400 Bad Request"
					send_err "fusslink_set_failed"
				}
				if [ -z "$ROOT" ] && [ -x /etc/init.d/S99fusslink ]; then
					/etc/init.d/S99fusslink restart >/dev/null 2>&1 || true
				fi
				send_json "$out"
				;;
			pair)
				set -- pair --conf "$FL_CONF" --status "$FL_STATUS" --thingino-json "$THINGINO_JSON"
				[ -n "$srv" ] && set -- "$@" --server "$srv"
				[ -n "$lbl" ] && set -- "$@" --label "$lbl"
				[ -s "$FL_CA" ] && set -- "$@" --ca-file "$FL_CA"
				[ -n "$custom_srv" ] && set -- "$@" "$custom_srv"
				out=$("$FUSSLINK" "$@" 2>/dev/null) || {
					[ -n "$out" ] && send_json "$out" "502 Bad Gateway"
					send_err "fusslink_pair_failed" "502 Bad Gateway"
				}
				send_json "$out"
				;;
			unpair)
				out=$("$FUSSLINK" unpair --conf "$FL_CONF" --status "$FL_STATUS" --thingino-json "$THINGINO_JSON" 2>/dev/null) || {
					[ -n "$out" ] && send_json "$out" "400 Bad Request"
					send_err "fusslink_unpair_failed"
				}
				if [ -z "$ROOT" ] && [ -x /etc/init.d/S99fusslink ]; then
					/etc/init.d/S99fusslink stop >/dev/null 2>&1 || true
				fi
				send_json "$out"
				;;
			*)
				send_err "invalid_action"
				;;
		esac
		;;

	/api/fusscam/ca)
		require_pw_for_fusscam
		if [ "$METHOD" = "GET" ]; then
			has="false"; [ -s "$FL_CA" ] && has="true"
			send_json "{\"ok\":true,\"has_custom_ca\":$has}"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		clr=$(form_get "clear")
		if [ "$clr" = "1" ]; then
			rm -f "$FL_CA"
			send_json '{"ok":true,"has_custom_ca":false}'
		fi
		pem=$(form_get "pem")
		case "$pem" in
			*"-----BEGIN CERTIFICATE-----"*"-----END CERTIFICATE-----"*)
				mkdir -p "$(dirname "$FL_CA")"
				umask 077
				printf '%s\n' "$pem" > "$FL_CA"
				send_json '{"ok":true,"has_custom_ca":true}'
				;;
			*)
				send_err "invalid_pem_certificate"
				;;
		esac
		;;

	/api/wifi/scan)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		if [ -x "$WIFI_APPLY" ]; then
			out=$("$WIFI_APPLY" scan 2>/dev/null) && send_json "$out"
		fi
		send_json '{"ok":true,"source":"none","networks":[]}'
		;;

	/api/wifi)
		[ -x "$WIFI_APPLY" ] || send_err "wifi_apply_unavailable" "500 Internal Server Error"
		if [ "$METHOD" = "GET" ]; then
			out=$("$WIFI_APPLY" status 2>/dev/null) || send_err "wifi_status_failed" "500 Internal Server Error"
			send_json "$out"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		ssid=$(form_get "ssid")
		pass=$(form_get "pass")
		has_cntrl "$ssid" && send_err "invalid_ssid"
		has_cntrl "$pass" && send_err "invalid_passphrase"
		out=$("$WIFI_APPLY" connect "$ssid" "$pass" --background 2>/dev/null) || {
			[ -n "$out" ] && send_json "$out" "400 Bad Request"
			send_err "wifi_connect_failed"
		}
		send_json "$out"
		;;

	/api/time)
		if [ "$METHOD" = "GET" ]; then
			tzn=$(conf_get "$UI_CONF" "tz_name" "")
			[ -z "$tzn" ] && [ -r "${ROOT}/etc/timezone" ] && tzn=$(tr -d '\r\n' < "${ROOT}/etc/timezone")
			[ -n "$tzn" ] || tzn="UTC"
			tzp=""
			[ -r "${ROOT}/etc/TZ" ] && tzp=$(tr -d '\r\n' < "${ROOT}/etc/TZ")
			[ -n "$tzp" ] || tzp="UTC0"
			ntp=$(conf_get "$UI_CONF" "ntp" "pool.ntp.org")
			now_s=$(date -u +"%Y-%m-%d %H:%M:%S UTC" 2>/dev/null || echo "")
			send_json "{\"ok\":true,\"tz_name\":\"$(json_esc "$tzn")\",\"tz_posix\":\"$(json_esc "$tzp")\",\"ntp\":\"$(json_esc "$ntp")\",\"utc_time\":\"$(json_esc "$now_s")\"}"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		tzn=$(form_get "tz_name")
		tzp=$(form_get "tz_posix")
		ntp=$(form_get "ntp")
		if [ -n "$tzn" ]; then
			valid_tz_name "$tzn" || send_err "invalid_timezone"
		fi
		if [ -n "$tzp" ]; then
			valid_tz_posix "$tzp" || send_err "invalid_tz_posix"
		fi
		if [ -n "$ntp" ]; then
			valid_ntp_host "$ntp" || send_err "invalid_ntp_server"
		fi
		if [ -n "$tzn" ]; then
			conf_set "$UI_CONF" "tz_name" "$tzn"
			mkdir -p "${ROOT}/etc"
			printf '%s\n' "$tzn" > "${ROOT}/etc/timezone"
		fi
		if [ -n "$ntp" ]; then
			conf_set "$UI_CONF" "ntp" "$ntp"
		fi
		if [ -z "$ROOT" ]; then
			if command -v timectl >/dev/null 2>&1; then
				[ -n "$tzn" ] && timectl set-timezone --source user "$tzn" >/dev/null 2>&1 || true
				[ -n "$ntp" ] && timectl set-ntp "$ntp" --source user >/dev/null 2>&1 || true
				( [ -x /etc/init.d/S49ntpd ] && /etc/init.d/S49ntpd restart >/dev/null 2>&1 || true; timectl sync >/dev/null 2>&1 || true ) </dev/null >/dev/null 2>&1 &
			fi
		fi
		# Apply explicit tz_posix AFTER timectl so custom POSIX TZ overrides persist across reboot
		if [ -n "$tzp" ]; then
			apply_tz_posix "$tzp"
		fi
		send_json '{"ok":true,"msg":"Time zone & NTP updated"}'
		;;

	/api/password|/api/auth)
		if [ "$METHOD" = "GET" ]; then
			pw_set="false"; pw_is_set && pw_set="true"
			auth_en="false"; auth_is_enabled && auth_en="true"
			au=$(conf_get "$AUTH_CONF" "admin_user" "admin")
			sync_ro=$(conf_get "$AUTH_CONF" "sync_rtsp_onvif" "1")
			send_json "{\"ok\":true,\"auth_enabled\":$auth_en,\"admin_password_set\":$pw_set,\"username\":\"$(json_esc "$au")\",\"sync_rtsp_onvif\":$([ "$sync_ro" = "1" ] && echo true || echo false)}"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		act=$(form_get "action")
		if [ "$act" = "clear" ] || [ "$act" = "remove" ]; then
			if is_managed; then
				send_json '{"ok":false,"error":"managed_by_nvr","msg":"Cannot remove password while camera is managed by NVR; unadopt first."}' "409 Conflict"
			fi
			clear_admin_auth 0
			send_json '{"ok":true,"auth_enabled":false,"admin_password_set":false,"ssh_enabled":false,"msg":"Password removed; Web UI is open on LAN and SSH is disabled"}'
		fi
		au=$(form_get "username")
		[ -n "$au" ] || au=$(form_get "admin_user")
		[ -n "$au" ] || au=$(conf_get "$AUTH_CONF" "admin_user" "admin")
		valid_user_str "$au" || send_err "invalid_username"
		pw=$(form_get "password")
		[ -n "$pw" ] || pw=$(form_get "admin_pass")
		has_cntrl "$pw" && send_err "invalid_password_chars"
		if [ "${#pw}" -lt 8 ] || [ "${#pw}" -gt 64 ]; then
			send_err "password_length_8_to_64"
		fi
		sync_ro="1"
		if form_has "sync_rtsp_onvif"; then
			sv=$(form_get "sync_rtsp_onvif")
			[ "$sv" = "0" ] || [ "$sv" = "false" ] && sync_ro="0" || sync_ro="1"
		fi
		apply_admin_auth "$au" "$pw" "$sync_ro"
		send_json "{\"ok\":true,\"auth_enabled\":true,\"admin_password_set\":true,\"username\":\"$(json_esc "$au")\",\"sync_rtsp_onvif\":$([ "$sync_ro" = "1" ] && echo true || echo false),\"ssh_enabled\":true}"
		;;

	/api/rtsp)
		if [ "$METHOD" = "GET" ]; then
			r_auth=$(conf_get "$UI_CONF" "rtsp_auth_required" "0")
			r_mode=$(conf_get "$UI_CONF" "rtsp_auth_mode" "both")
			r_user=$(conf_get "$UI_CONF" "rtsp_user" "admin")
			r_pset=$(conf_get "$UI_CONF" "rtsp_pass_set" "0")
			r_port=$(conf_get "$UI_CONF" "rtsp_port" "554")
			r_c0=$(conf_get "$UI_CONF" "rtsp_ch0" "ch0")
			r_c1=$(conf_get "$UI_CONF" "rtsp_ch1" "ch1")
			if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1; then
				for _pc in /run/prudynt.json /etc/prudynt.json; do
					[ -r "$_pc" ] || continue
					_v=$(jct "$_pc" get rtsp.username 2>/dev/null | tr -d '"\r\n' || true); [ -n "$_v" ] && r_user="$_v"
					_v=$(jct "$_pc" get rtsp.port 2>/dev/null | tr -d '"\r\n' || true); case "$_v" in ''|*[!0-9]*) ;; *) r_port="$_v" ;; esac
					_v=$(jct "$_pc" get rtsp.auth_mode 2>/dev/null | tr -d '"\r\n' || true); [ -n "$_v" ] && r_mode="$_v"
					_v=$(jct "$_pc" get rtsp.auth_required 2>/dev/null | tr -d '"\r\n' || true); [ "$_v" = "false" ] && r_auth="0"; [ "$_v" = "true" ] && r_auth="1"
					_v=$(jct "$_pc" get stream0.rtsp_endpoint 2>/dev/null | tr -d '"\r\n' || true); [ -n "$_v" ] && r_c0="$_v"
					_v=$(jct "$_pc" get stream1.rtsp_endpoint 2>/dev/null | tr -d '"\r\n' || true); [ -n "$_v" ] && r_c1="$_v"
					break
				done
			fi
			send_json "{\"ok\":true,\"auth_required\":$([ "$r_auth" = "1" ] && echo true || echo false),\"auth_mode\":\"$(json_esc "$r_mode")\",\"username\":\"$(json_esc "$r_user")\",\"password_set\":$([ "$r_pset" = "1" ] && echo true || echo false),\"port\":$r_port,\"ch0_path\":\"$(json_esc "$r_c0")\",\"ch1_path\":\"$(json_esc "$r_c1")\"}"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		r_auth=$(conf_get "$UI_CONF" "rtsp_auth_required" "0")
		r_mode=$(conf_get "$UI_CONF" "rtsp_auth_mode" "both")
		r_user=$(conf_get "$UI_CONF" "rtsp_user" "admin")
		r_pset=$(conf_get "$UI_CONF" "rtsp_pass_set" "0")
		r_port=$(conf_get "$UI_CONF" "rtsp_port" "554")
		r_c0=$(conf_get "$UI_CONF" "rtsp_ch0" "ch0")
		r_c1=$(conf_get "$UI_CONF" "rtsp_ch1" "ch1")
		r_pass=""
		if form_has "auth_required"; then
			v=$(form_get "auth_required")
			[ "$v" = "0" ] || [ "$v" = "false" ] && r_auth="0" || r_auth="1"
		fi
		if form_has "auth_mode"; then
			v=$(form_get "auth_mode")
			case "$v" in digest|basic|both) r_mode="$v" ;; *) send_err "invalid_auth_mode" ;; esac
		fi
		if form_has "username"; then
			v=$(form_get "username")
			valid_user_str "$v" || send_err "invalid_rtsp_username"
			r_user="$v"
		fi
		if form_has "password"; then
			v=$(form_get "password")
			if [ -n "$v" ]; then
				has_cntrl "$v" && send_err "invalid_password_chars"
				[ "${#v}" -ge 4 ] && [ "${#v}" -le 64 ] || send_err "rtsp_password_length_4_to_64"
				r_pass="$v"
			fi
		fi
		if [ "$r_auth" = "1" ] && [ -z "$r_pass" ] && [ "$r_pset" != "1" ]; then
			send_err "rtsp_password_required"
		fi
		if form_has "port"; then
			v=$(form_get "port")
			case "$v" in ''|*[!0-9]*) send_err "invalid_rtsp_port" ;; esac
			[ "$v" -ge 1 ] && [ "$v" -le 65535 ] || send_err "invalid_rtsp_port"
			r_port="$v"
		fi
		if form_has "ch0_path"; then
			v=$(form_get "ch0_path")
			valid_path_str "$v" || send_err "invalid_stream_path"
			r_c0="$v"
		fi
		if form_has "ch1_path"; then
			v=$(form_get "ch1_path")
			valid_path_str "$v" || send_err "invalid_stream_path"
			r_c1="$v"
		fi
		conf_set "$UI_CONF" "rtsp_auth_required" "$r_auth"
		conf_set "$UI_CONF" "rtsp_auth_mode" "$r_mode"
		conf_set "$UI_CONF" "rtsp_user" "$r_user"
		if [ -n "$r_pass" ]; then
			conf_set "$UI_CONF" "rtsp_pass_set" "1"
			r_pset="1"
		fi
		conf_set "$UI_CONF" "rtsp_port" "$r_port"
		conf_set "$UI_CONF" "rtsp_ch0" "$r_c0"
		conf_set "$UI_CONF" "rtsp_ch1" "$r_c1"
		if [ -z "$ROOT" ] && command -v prudynt-config >/dev/null 2>&1; then
			prudynt-config set rtsp.auth_required "$([ "$r_auth" = "1" ] && echo true || echo false)" >/dev/null 2>&1 || true
			prudynt-config set rtsp.auth_mode "$r_mode" >/dev/null 2>&1 || true
			prudynt_set_str rtsp.username "$r_user"
			[ -n "$r_pass" ] && prudynt_set_str rtsp.password "$r_pass"
			prudynt-config set rtsp.port "$r_port" >/dev/null 2>&1 || true
			prudynt_set_str stream0.rtsp_endpoint "$r_c0"
			prudynt_set_str stream1.rtsp_endpoint "$r_c1"
		fi
		if [ "$(conf_get "$UI_CONF" "onvif_sync_rtsp" "1")" = "1" ]; then
			conf_set "$UI_CONF" "onvif_auth_required" "$r_auth"
			if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1 && [ -f "$ONVIF_JSON" ]; then
				jct "$ONVIF_JSON" set server.auth_required "$([ "$r_auth" = "1" ] && echo true || echo false)" >/dev/null 2>&1 || true
			fi
		fi
		sync_onvif_urls "$r_port" "$r_c0" "$r_c1"
		if [ -z "$ROOT" ] && [ -x /etc/init.d/S31prudynt ]; then
			( sleep 1; /etc/init.d/S31prudynt restart >/dev/null 2>&1 ) </dev/null >/dev/null 2>&1 &
		fi
		send_json "{\"ok\":true,\"auth_required\":$([ "$r_auth" = "1" ] && echo true || echo false),\"auth_mode\":\"$(json_esc "$r_mode")\",\"username\":\"$(json_esc "$r_user")\",\"password_set\":$([ "$r_pset" = "1" ] && echo true || echo false),\"port\":$r_port,\"ch0_path\":\"$(json_esc "$r_c0")\",\"ch1_path\":\"$(json_esc "$r_c1")\",\"restarting\":true,\"msg\":\"RTSP settings saved and streamer restarting\"}"
		;;

	/api/onvif)
		if [ "$METHOD" = "GET" ]; then
			o_en="1"; [ -f "$ONVIF_DISABLED" ] && o_en="0"
			o_disc=$(conf_get "$UI_CONF" "onvif_discovery" "1")
			o_ev=$(conf_get "$UI_CONF" "onvif_events" "1")
			o_m2=$(conf_get "$UI_CONF" "onvif_media2" "0")
			o_auth=$(conf_get "$UI_CONF" "onvif_auth_required" "0")
			o_sync=$(conf_get "$UI_CONF" "onvif_sync_rtsp" "1")
			o_user=$(conf_get "$UI_CONF" "onvif_user" "")
			o_pset=$(conf_get "$UI_CONF" "onvif_pass_set" "0")
			r_user=$(conf_get "$UI_CONF" "rtsp_user" "admin")
			r_pset=$(conf_get "$UI_CONF" "rtsp_pass_set" "0")
			r_auth=$(conf_get "$UI_CONF" "rtsp_auth_required" "0")
			if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1; then
				for _pc in /run/prudynt.json /etc/prudynt.json; do
					[ -r "$_pc" ] || continue
					_v=$(jct "$_pc" get rtsp.username 2>/dev/null | tr -d '"\r\n' || true); [ -n "$_v" ] && r_user="$_v"
					_v=$(jct "$_pc" get rtsp.auth_required 2>/dev/null | tr -d '"\r\n' || true); [ "$_v" = "false" ] && r_auth="0"; [ "$_v" = "true" ] && r_auth="1"
					break
				done
				if [ -r "$ONVIF_JSON" ]; then
					_v=$(jct "$ONVIF_JSON" get server.auth_required 2>/dev/null | tr -d '"\r\n' || true); [ "$_v" = "false" ] && o_auth="0"; [ "$_v" = "true" ] && o_auth="1"
					_v=$(jct "$ONVIF_JSON" get server.username 2>/dev/null | tr -d '"\r\n' || true); [ -n "$_v" ] && { o_user="$_v"; o_sync="0"; }
				fi
			fi
			eff_auth="$o_auth"
			if [ "$o_sync" = "1" ]; then
				eff_user="$r_user"
				[ "$r_auth" = "0" ] && eff_auth="0"
				eff_pset="$r_pset"
			else
				eff_user="${o_user:-$r_user}"
				eff_pset="$o_pset"
			fi
			send_json "{\"ok\":true,\"enabled\":$([ "$o_en" = "1" ] && echo true || echo false),\"discovery\":$([ "$o_disc" = "1" ] && echo true || echo false),\"events\":$([ "$o_ev" = "1" ] && echo true || echo false),\"media2\":$([ "$o_m2" = "1" ] && echo true || echo false),\"auth_required\":$([ "$eff_auth" = "1" ] && echo true || echo false),\"sync_rtsp\":$([ "$o_sync" = "1" ] && echo true || echo false),\"username\":\"$(json_esc "$eff_user")\",\"custom_username\":\"$(json_esc "$o_user")\",\"password_set\":$([ "$eff_pset" = "1" ] && echo true || echo false),\"custom_password_set\":$([ "$o_pset" = "1" ] && echo true || echo false),\"port\":80,\"service_path\":\"/onvif/device_service\"}"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		o_en="1"; [ -f "$ONVIF_DISABLED" ] && o_en="0"
		o_disc=$(conf_get "$UI_CONF" "onvif_discovery" "1")
		o_ev=$(conf_get "$UI_CONF" "onvif_events" "1")
		o_m2=$(conf_get "$UI_CONF" "onvif_media2" "0")
		o_auth=$(conf_get "$UI_CONF" "onvif_auth_required" "0")
		o_sync=$(conf_get "$UI_CONF" "onvif_sync_rtsp" "1")
		o_user=$(conf_get "$UI_CONF" "onvif_user" "")
		o_pset=$(conf_get "$UI_CONF" "onvif_pass_set" "0")
		r_pset=$(conf_get "$UI_CONF" "rtsp_pass_set" "0")
		o_pass=""
		if form_has "enabled"; then
			v=$(form_get "enabled"); [ "$v" = "0" ] || [ "$v" = "false" ] && o_en="0" || o_en="1"
		fi
		if form_has "discovery"; then
			v=$(form_get "discovery"); [ "$v" = "0" ] || [ "$v" = "false" ] && o_disc="0" || o_disc="1"
		fi
		if form_has "events"; then
			v=$(form_get "events"); [ "$v" = "0" ] || [ "$v" = "false" ] && o_ev="0" || o_ev="1"
		fi
		if form_has "media2"; then
			v=$(form_get "media2"); [ "$v" = "0" ] || [ "$v" = "false" ] && o_m2="0" || o_m2="1"
		fi
		if form_has "auth_required"; then
			v=$(form_get "auth_required"); [ "$v" = "0" ] || [ "$v" = "false" ] && o_auth="0" || o_auth="1"
		fi
		if form_has "sync_rtsp"; then
			v=$(form_get "sync_rtsp"); [ "$v" = "0" ] || [ "$v" = "false" ] && o_sync="0" || o_sync="1"
		fi
		if [ "$o_sync" = "1" ]; then
			if [ "$o_auth" = "1" ] && [ "$r_pset" != "1" ]; then
				send_err "rtsp_password_required"
			fi
		else
			if form_has "username"; then
				v=$(form_get "username")
				if [ -n "$v" ]; then
					valid_user_str "$v" || send_err "invalid_onvif_username"
					o_user="$v"
				elif [ "$o_auth" = "0" ]; then
					o_user=""
				else
					send_err "invalid_onvif_username"
				fi
			fi
			if form_has "password"; then
				v=$(form_get "password")
				if [ -n "$v" ]; then
					has_cntrl "$v" && send_err "invalid_password_chars"
					[ "${#v}" -ge 4 ] && [ "${#v}" -le 64 ] || send_err "onvif_password_length_4_to_64"
					o_pass="$v"
				fi
			fi
			if [ "$o_auth" = "1" ] && [ -z "$o_user" ]; then
				send_err "invalid_onvif_username"
			fi
			if [ "$o_auth" = "1" ] && [ -z "$o_pass" ] && [ "$o_pset" != "1" ]; then
				send_err "onvif_password_required"
			fi
		fi
		mkdir -p "$(dirname "$ONVIF_DISABLED")"
		if [ "$o_en" = "0" ]; then
			printf '1\n' > "$ONVIF_DISABLED"
		else
			rm -f "$ONVIF_DISABLED"
		fi
		conf_set "$UI_CONF" "onvif_discovery" "$o_disc"
		conf_set "$UI_CONF" "onvif_events" "$o_ev"
		conf_set "$UI_CONF" "onvif_media2" "$o_m2"
		conf_set "$UI_CONF" "onvif_auth_required" "$o_auth"
		conf_set "$UI_CONF" "onvif_sync_rtsp" "$o_sync"
		if [ "$o_sync" = "0" ]; then
			conf_set "$UI_CONF" "onvif_user" "$o_user"
			if [ -n "$o_pass" ]; then
				conf_set "$UI_CONF" "onvif_pass_set" "1"
				o_pset="1"
			fi
		else
			conf_set "$UI_CONF" "onvif_user" ""
			conf_set "$UI_CONF" "onvif_pass_set" "0"
			o_pset="0"
		fi
		if [ -z "$ROOT" ] && command -v jct >/dev/null 2>&1 && [ -f "$ONVIF_JSON" ]; then
			jct "$ONVIF_JSON" set adv_enable_media2 "$([ "$o_m2" = "1" ] && echo true || echo false)" >/dev/null 2>&1 || true
			jct "$ONVIF_JSON" set events_enable "$o_ev" >/dev/null 2>&1 || true
			jct "$ONVIF_JSON" set server.auth_required "$([ "$o_auth" = "1" ] && echo true || echo false)" >/dev/null 2>&1 || true
			if [ "$o_sync" = "0" ]; then
				jct_set_str "$ONVIF_JSON" server.username "$o_user"
				[ -n "$o_pass" ] && jct_set_str "$ONVIF_JSON" server.password "$o_pass"
			else
				jct "$ONVIF_JSON" set server.username "" >/dev/null 2>&1 || true
				jct "$ONVIF_JSON" set server.password "" >/dev/null 2>&1 || true
			fi
		fi
		if [ -z "$ROOT" ]; then
			if [ -x /etc/init.d/S96onvif_discovery ]; then
				if [ "$o_en" = "1" ] && [ "$o_disc" = "1" ]; then
					/etc/init.d/S96onvif_discovery restart >/dev/null 2>&1 || true
				else
					/etc/init.d/S96onvif_discovery stop >/dev/null 2>&1 || true
				fi
			fi
			if [ -x /etc/init.d/S97onvif_notify ]; then
				if [ "$o_en" = "1" ] && [ "$o_ev" = "1" ]; then
					/etc/init.d/S97onvif_notify restart >/dev/null 2>&1 || true
				else
					/etc/init.d/S97onvif_notify stop >/dev/null 2>&1 || true
				fi
			fi
		fi
		r_user=$(conf_get "$UI_CONF" "rtsp_user" "admin")
		[ "$o_sync" = "1" ] && { eff_user="$r_user"; eff_pset="$r_pset"; } || { eff_user="${o_user:-$r_user}"; eff_pset="$o_pset"; }
		send_json "{\"ok\":true,\"enabled\":$([ "$o_en" = "1" ] && echo true || echo false),\"discovery\":$([ "$o_disc" = "1" ] && echo true || echo false),\"events\":$([ "$o_ev" = "1" ] && echo true || echo false),\"media2\":$([ "$o_m2" = "1" ] && echo true || echo false),\"auth_required\":$([ "$o_auth" = "1" ] && echo true || echo false),\"sync_rtsp\":$([ "$o_sync" = "1" ] && echo true || echo false),\"username\":\"$(json_esc "$eff_user")\",\"custom_username\":\"$(json_esc "$o_user")\",\"password_set\":$([ "$eff_pset" = "1" ] && echo true || echo false),\"custom_password_set\":$([ "$o_pset" = "1" ] && echo true || echo false),\"port\":80,\"service_path\":\"/onvif/device_service\",\"msg\":\"ONVIF settings saved\"}"
		;;

	/api/ssh)
		[ -x "$SSH_CTL" ] || send_err "ssh_ctl_unavailable" "500 Internal Server Error"
		if [ "$METHOD" = "GET" ]; then
			out=$("$SSH_CTL" status 2>/dev/null) || send_err "ssh_status_failed" "500 Internal Server Error"
			send_json "$out"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		if form_has "authorized_keys"; then
			keys=$(form_get "authorized_keys")
			"$SSH_CTL" set-keys "$keys" >/dev/null 2>&1 || send_err "ssh_keys_failed"
		fi
		if form_has "enabled"; then
			en=$(form_get "enabled")
			if [ "$en" = "1" ] || [ "$en" = "true" ]; then
				_kc=0
				if [ -r "$SSH_KEYS" ]; then
					_kc=$(awk '/^(ssh-|ecdsa-|sk-)/ { c++ } END { print c + 0 }' "$SSH_KEYS" 2>/dev/null || echo 0)
				fi
				if ! pw_is_set && [ "$_kc" -le 0 ]; then
					send_json '{"ok":false,"error":"ssh_requires_password_or_key","msg":"Set an admin password or install an SSH public key before enabling SSH."}' "403 Forbidden"
				fi
				"$SSH_CTL" on >/dev/null 2>&1 || send_err "ssh_enable_failed"
			else
				"$SSH_CTL" off >/dev/null 2>&1 || send_err "ssh_disable_failed"
			fi
		fi
		out=$("$SSH_CTL" status 2>/dev/null) || send_err "ssh_status_failed" "500 Internal Server Error"
		send_json "$out"
		;;

	/api/console)
		[ -x "$CONSOLE_AUTH" ] || send_err "console_auth_unavailable" "500 Internal Server Error"
		if [ "$METHOD" = "GET" ]; then
			out=$("$CONSOLE_AUTH" status 2>/dev/null) || send_err "console_auth_failed" "500 Internal Server Error"
			send_json "$out"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		req=$(form_get "require_login")
		case "$req" in
			1|true|on|enable)
				out=$("$CONSOLE_AUTH" on 2>/dev/null) || send_err "console_auth_failed" "500 Internal Server Error"
				send_json "$out"
				;;
			0|false|off|disable)
				out=$("$CONSOLE_AUTH" off 2>/dev/null) || send_err "console_auth_failed" "500 Internal Server Error"
				send_json "$out"
				;;
			*)
				send_err "invalid_require_login"
				;;
		esac
		;;

	/api/stream.mp4)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		mp4_ch="1"
		mp4_qs="${QUERY_STRING:-}"
		[ -z "$mp4_qs" ] && [ "$URI" != "$PATH_ONLY" ] && mp4_qs="${URI#*\?}"
		case "$mp4_qs" in
			*stream=hd*|*ch=0*) mp4_ch="0" ;;
			*stream=sd*|*ch=1*) mp4_ch="1" ;;
		esac
		if [ -n "${WYZE_STREAM_MP4_BIN:-}" ] && [ -x "$WYZE_STREAM_MP4_BIN" ]; then
			printf 'Status: 200 OK\r\nContent-Type: video/mp4\r\nX-Stream-Channel: ch%s\r\nCache-Control: no-store\r\n\r\n' "$mp4_ch"
			exec "$WYZE_STREAM_MP4_BIN" "$mp4_ch"
		fi
		if [ -z "$ROOT" ] && command -v curl >/dev/null 2>&1; then
			p_port=""
			if command -v jct >/dev/null 2>&1; then
				for p_cfg in /run/prudynt.json /etc/prudynt.json; do
					[ -r "$p_cfg" ] || continue
					p_port=$(jct "$p_cfg" get http.port 2>/dev/null | tr -d '"\r\n' || true)
					[ -n "$p_port" ] && break
				done
			fi
			case "$p_port" in ''|*[!0-9]*) p_port="8080" ;; esac
			p_tok=""
			if [ -r /etc/thingino-api.key ]; then
				p_key=$(tr -d '\r\n' < /etc/thingino-api.key 2>/dev/null || true)
				[ -n "$p_key" ] && p_tok="?token=${p_key}"
			fi
			printf 'Status: 200 OK\r\nContent-Type: video/mp4\r\nX-Stream-Channel: ch%s\r\nCache-Control: no-store\r\n\r\n' "$mp4_ch"
			exec curl -sS -N --connect-timeout 3 "http://127.0.0.1:${p_port}/ch${mp4_ch}.mp4${p_tok}"
		fi
		send_err "stream_unavailable" "503 Service Unavailable"
		;;

	/api/stream.mjpg)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		mjpg_bin=""
		if [ -n "${WYZE_PRUDYNTCTL:-}" ] && [ -x "$WYZE_PRUDYNTCTL" ]; then
			mjpg_bin="$WYZE_PRUDYNTCTL"
		elif [ -z "$ROOT" ] && command -v prudyntctl >/dev/null 2>&1; then
			mjpg_bin=$(command -v prudyntctl)
		fi
		mjpg_qs="${QUERY_STRING:-}"
		[ -z "$mjpg_qs" ] && [ "$URI" != "$PATH_ONLY" ] && mjpg_qs="${URI#*\?}"
		mjpg_fps="15"; mjpg_q="65"; mjpg_w="640"; mjpg_h="360"
		case "$mjpg_qs" in
			*stream=hd*|*ch=0*) mjpg_fps="10"; mjpg_q="75"; mjpg_w="1280"; mjpg_h="720" ;;
		esac
		printf 'Status: 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=wyzemjpegboundary\r\nCache-Control: no-store\r\n\r\n'
		if [ -n "$mjpg_bin" ]; then
			exec "$mjpg_bin" mjpeg -c 0 -f "$mjpg_fps" -q "$mjpg_q" -w "$mjpg_w" -h "$mjpg_h" -b wyzemjpegboundary
		fi
		printf -- '--wyzemjpegboundary\r\nContent-Type: image/jpeg\r\n\r\n'
		printf '\377\330\377\340\000\020JFIF\000\001\001\000\000\001\000\001\000\000\377\333\000C\000\003\002\002\003\002\002\003\003\003\003\004\003\003\004\005\010\005\005\004\004\005\012\007\007\006\010\014\012\014\014\013\012\013\013\015\016\022\020\015\016\021\016\013\013\020\026\020\021\023\024\025\025\025\014\017\027\030\026\024\030\022\024\025\024\377\300\000\013\010\000\001\000\001\001\001\021\000\377\304\000\024\000\001\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000\011\377\304\000\024\020\001\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000\377\332\000\010\001\001\000\000?\000\122\377\331\r\n'
		exit 0
		;;

	/api/snapshot.jpg|/api/snapshot)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		snap_bin=""
		if [ -n "${WYZE_PRUDYNTCTL:-}" ] && [ -x "$WYZE_PRUDYNTCTL" ]; then
			snap_bin="$WYZE_PRUDYNTCTL"
		elif [ -z "$ROOT" ] && command -v prudyntctl >/dev/null 2>&1; then
			snap_bin=$(command -v prudyntctl)
		fi
		if [ -n "$snap_bin" ]; then
			snap_q="85"
			snap_chs="0"
			snap_qs="${QUERY_STRING:-}"
			[ -z "$snap_qs" ] && [ "$URI" != "$PATH_ONLY" ] && snap_qs="${URI#*\?}"
			case "$snap_qs" in
				*stream=sd*) snap_q="65"; snap_chs="1 0" ;;
				*stream=hd*) snap_q="85"; snap_chs="0" ;;
			esac
			mkdir -p "${ROOT}/tmp"
			tmp_snap="${ROOT}/tmp/snap.$$"
			trap 'rm -f "$tmp_snap"' EXIT HUP INT TERM PIPE
			for snap_ch in $snap_chs; do
				if "$snap_bin" snapshot -c "$snap_ch" -q "$snap_q" >"$tmp_snap" 2>/dev/null && [ -s "$tmp_snap" ]; then
					soi=$(hexdump -n 2 -v -e '1/1 "%02x"' "$tmp_snap" 2>/dev/null | tr -d ' \r\n')
					if [ "$soi" = "ffd8" ]; then
						printf 'Status: 200 OK\r\nContent-Type: image/jpeg\r\nX-Snapshot-Source: prudynt-ch%s\r\nCache-Control: no-store\r\n\r\n' "$snap_ch"
						cat "$tmp_snap"
						rm -f "$tmp_snap"
						exit 0
					fi
				fi
				rm -f "$tmp_snap"
			done
		fi
		# Minimal 1x1 JPEG placeholder when Prudynt streamer is offline or mocked
		printf 'Status: 200 OK\r\nContent-Type: image/jpeg\r\nX-Snapshot-Source: placeholder\r\nCache-Control: no-store\r\n\r\n'
		printf '\377\330\377\340\000\020JFIF\000\001\001\000\000\001\000\001\000\000\377\333\000C\000\003\002\002\003\002\002\003\003\003\003\004\003\003\004\005\010\005\005\004\004\005\012\007\007\006\010\014\012\014\014\013\012\013\013\015\016\022\020\015\016\021\016\013\013\020\026\020\021\023\024\025\025\025\014\017\027\030\026\024\030\022\024\025\024\377\300\000\013\010\000\001\000\001\001\001\021\000\377\304\000\024\000\001\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000\011\377\304\000\024\020\001\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000\000\377\332\000\010\001\001\000\000?\000\122\377\331'
		exit 0
		;;

	/api/events)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		if [ -s "$EVENTS_FILE" ]; then
			evs=$(tail -n 20 "$EVENTS_FILE" | awk 'NF { printf "%s%s", (c++?",":""), $0 }')
			send_json "{\"ok\":true,\"events\":[$evs]}"
		fi
		send_json '{"ok":true,"events":[]}'
		;;

	/api/ai/live)
		[ "$METHOD" = "GET" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		ai_rdir="${ROOT}/run/wyze-ai"
		ai_en="true"
		ai_iv="3"
		if [ -r "${ROOT}/etc/wyze-bulb-ai.conf" ]; then
			while IFS='=' read -r _ak _av; do
				case "$_ak" in
					AI_ENABLED) [ "$_av" = "0" ] && ai_en="false" || ai_en="true" ;;
					AI_INTERVAL) case "$_av" in ''|*[!0-9]*) ;; *) ai_iv="$_av" ;; esac ;;
				esac
			done < "${ROOT}/etc/wyze-bulb-ai.conf"
		fi
		ai_now=$(date +%s 2>/dev/null || echo 0)
		ai_mono=$(mono_now)
		if [ "$ai_en" = "true" ]; then
			mkdir -p "$ai_rdir" 2>/dev/null || true
			printf '%s\n' "$ai_mono" > "${ai_rdir}/live_viewer" 2>/dev/null || true
		fi
		ai_run="false"
		if [ -r "${ai_rdir}/daemon.pid" ]; then
			IFS= read -r _dp < "${ai_rdir}/daemon.pid" 2>/dev/null || _dp=""
			[ -n "$_dp" ] && kill -0 "$_dp" 2>/dev/null && ai_run="true"
		fi
		ai_last='{"seq":0,"ts":0,"ts_ms":0,"inference_ms":0,"preprocess_ms":0,"count":0,"detections":[]}'
		if [ -s "${ai_rdir}/last.json" ]; then
			IFS= read -r _al < "${ai_rdir}/last.json" 2>/dev/null || _al=""
			[ -n "$_al" ] && ai_last="$_al"
		fi
		send_json "{\"ok\":true,\"enabled\":$ai_en,\"running\":$ai_run,\"live_boost\":$ai_en,\"interval_sec\":$ai_iv,\"server_ts\":$ai_now,\"last\":$ai_last}"
		;;

	/api/ai)
		if [ ! -x "$AI_CTL" ]; then
			send_json '{"ok":true,"nna_ready":false,"nna_version":"none","oram_kb":0,"nmem_mb":0,"runtime":"unavailable","model_installed":false,"enabled":false,"running":false,"threshold":0.45,"interval_sec":3,"floodlight_on_person":false,"floodlight_hold_sec":30,"save_snapshot":true,"save_clip":false,"cooldown_sec":30,"webhook_url":"","event_storage":"ram","event_count":0,"classes":["person","vehicle","cat","dog"],"last":{"seq":0,"ts":0,"inference_ms":0,"preprocess_ms":0,"count":0,"detections":[]}}'
		fi
		if [ "$METHOD" = "GET" ]; then
			out=$(CCTV_TEST_ROOT="$ROOT" "$AI_CTL" status 2>/dev/null) || send_err "ai_status_failed" "500 Internal Server Error"
			send_json "$out"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		ai_act=$(form_get "action")
		if [ "$ai_act" = "detect" ]; then
			out=$(CCTV_TEST_ROOT="$ROOT" "$AI_CTL" detect 2>/dev/null) || {
				[ -n "$out" ] && send_json "$out" "503 Service Unavailable"
				send_err "ai_detect_failed" "500 Internal Server Error"
			}
			send_json "$out"
		fi
		if [ "$ai_act" = "test_webhook" ]; then
			out=$(CCTV_TEST_ROOT="$ROOT" "$AI_CTL" test-webhook 2>/dev/null) || {
				[ -n "$out" ] && send_json "$out" "400 Bad Request"
				send_err "webhook_test_failed" "400 Bad Request"
			}
			send_json "$out"
		fi
		set -- config
		ai_en=$(form_get "enabled")
		[ -n "$ai_en" ] && set -- "$@" enabled "$ai_en"
		ai_th=$(form_get "threshold")
		if [ -n "$ai_th" ]; then
			valid_threshold "$ai_th" || send_err "invalid_threshold"
			set -- "$@" threshold "$ai_th"
		fi
		ai_iv=$(form_get "interval_sec")
		[ -n "$ai_iv" ] && set -- "$@" interval_sec "$ai_iv"
		ai_fl=$(form_get "floodlight_on_person")
		[ -n "$ai_fl" ] && set -- "$@" floodlight_on_person "$ai_fl"
		ai_fh=$(form_get "floodlight_hold_sec")
		[ -n "$ai_fh" ] && set -- "$@" floodlight_hold_sec "$ai_fh"
		ai_ss=$(form_get "save_snapshot")
		[ -n "$ai_ss" ] && set -- "$@" save_snapshot "$ai_ss"
		ai_sc=$(form_get "save_clip")
		[ -n "$ai_sc" ] && set -- "$@" save_clip "$ai_sc"
		ai_cd=$(form_get "cooldown_sec")
		[ -n "$ai_cd" ] && set -- "$@" cooldown_sec "$ai_cd"
		if form_has "webhook_url"; then
			ai_wh=$(form_get "webhook_url")
			has_cntrl "$ai_wh" && send_err "invalid_webhook_url"
			set -- "$@" webhook_url "$ai_wh"
		fi
		out=$(CCTV_TEST_ROOT="$ROOT" "$AI_CTL" "$@" 2>/dev/null) || {
			[ -n "$out" ] && send_json "$out" "400 Bad Request"
			send_err "ai_config_failed" "500 Internal Server Error"
		}
		send_json "$out"
		;;

	/api/ai/events)
		if [ ! -x "$AI_CTL" ]; then
			send_json '{"ok":true,"storage":"ram","dir":"/tmp/ai-events","events":[]}'
		fi
		if [ "$METHOD" = "GET" ]; then
			out=$(CCTV_TEST_ROOT="$ROOT" "$AI_CTL" events 2>/dev/null) || send_err "ai_events_failed" "500 Internal Server Error"
			send_json "$out"
		fi
		if [ "$METHOD" = "DELETE" ] || { [ "$METHOD" = "POST" ] && [ "$(form_get "action")" = "clear" ]; }; then
			out=$(CCTV_TEST_ROOT="$ROOT" "$AI_CTL" clear-events 2>/dev/null) || send_err "ai_clear_failed" "500 Internal Server Error"
			send_json "$out"
		fi
		send_err "method_not_allowed" "405 Method Not Allowed"
		;;

	/api/ai/event.jpg)
		[ "$METHOD" = "GET" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		[ -x "$AI_CTL" ] || send_err "not_found" "404 Not Found"
		ev_qs="${QUERY_STRING:-}"
		[ -z "$ev_qs" ] && [ "$URI" != "$PATH_ONLY" ] && ev_qs="${URI#*\?}"
		ev_id=$(printf '%s' "$ev_qs" | tr '&' '\n' | awk -F= '$1=="id"{print $2; exit}')
		case "$ev_id" in
			''|*[!0-9A-Za-z_-]*) send_err "invalid_event_id" "400 Bad Request" ;;
		esac
		ev_path=$(CCTV_TEST_ROOT="$ROOT" "$AI_CTL" event-jpg "$ev_id" 2>/dev/null) || send_err "event_not_found" "404 Not Found"
		[ -s "$ev_path" ] || send_err "event_not_found" "404 Not Found"
		printf 'Status: 200 OK\r\nContent-Type: image/jpeg\r\nCache-Control: private, max-age=60\r\nX-Content-Type-Options: nosniff\r\n\r\n'
		cat "$ev_path"
		exit 0
		;;

	/api/stream/config)
		if [ "$METHOD" = "GET" ]; then
			sc_codec=$(conf_get "$UI_CONF" "stream_codec" "H264")
			sc_res=$(conf_get "$UI_CONF" "stream_resolution" "1080p")
			sc_br=$(conf_get "$UI_CONF" "stream_bitrate" "2560")
			sc_fps=$(conf_get "$UI_CONF" "stream_fps" "15")
			sc_bri=$(conf_get "$UI_CONF" "isp_brightness" "128")
			sc_con=$(conf_get "$UI_CONF" "isp_contrast" "128")
			sc_sat=$(conf_get "$UI_CONF" "isp_saturation" "128")
			sc_shp=$(conf_get "$UI_CONF" "isp_sharpness" "128")
			send_json "{\"ok\":true,\"codec\":\"$(json_esc "$sc_codec")\",\"resolution\":\"$(json_esc "$sc_res")\",\"bitrate\":$sc_br,\"fps\":$sc_fps,\"brightness\":$sc_bri,\"contrast\":$sc_con,\"saturation\":$sc_sat,\"sharpness\":$sc_shp}"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		sc_restart=0
		sc_codec=$(form_get "codec")
		if [ -n "$sc_codec" ]; then
			case "$sc_codec" in
				H264|H265) ;;
				*) send_err "invalid_codec" ;;
			esac
		fi
		sc_res=$(form_get "resolution")
		if [ -n "$sc_res" ]; then
			case "$sc_res" in
				1080p|720p|3mp) ;;
				*) send_err "invalid_resolution" ;;
			esac
		fi
		sc_br=$(form_get "bitrate")
		if [ -n "$sc_br" ]; then
			case "$sc_br" in ''|*[!0-9]*) send_err "invalid_bitrate" ;; esac
			[ "$sc_br" -ge 512 ] && [ "$sc_br" -le 4096 ] || send_err "bitrate_out_of_range"
		fi
		sc_fps=$(form_get "fps")
		if [ -n "$sc_fps" ]; then
			case "$sc_fps" in 10|15|20|25) ;; *) send_err "invalid_fps" ;; esac
		fi
		for _iqk in brightness contrast saturation sharpness; do
			_iqv=$(form_get "$_iqk")
			if [ -n "$_iqv" ]; then
				case "$_iqv" in ''|*[!0-9]*) send_err "invalid_${_iqk}" ;; esac
				[ "$_iqv" -ge 0 ] && [ "$_iqv" -le 255 ] || send_err "${_iqk}_out_of_range"
			fi
		done
		if [ -n "$sc_codec" ]; then
			[ "$sc_codec" != "$(conf_get "$UI_CONF" "stream_codec" "H264")" ] && sc_restart=1
			conf_set "$UI_CONF" "stream_codec" "$sc_codec"
			if [ -z "$ROOT" ] && command -v prudynt-config >/dev/null 2>&1; then
				prudynt-config set stream0.format "$sc_codec" >/dev/null 2>&1 || true
			fi
		fi
		if [ -n "$sc_res" ]; then
			[ "$sc_res" != "$(conf_get "$UI_CONF" "stream_resolution" "1080p")" ] && sc_restart=1
			conf_set "$UI_CONF" "stream_resolution" "$sc_res"
			case "$sc_res" in
				3mp)   sc_w=2304; sc_h=1296; sc_s1buf=1 ;;
				720p)  sc_w=1280; sc_h=720;  sc_s1buf=2 ;;
				*)     sc_w=1920; sc_h=1080; sc_s1buf=2 ;;
			esac
			if [ -z "$ROOT" ] && command -v prudynt-config >/dev/null 2>&1; then
				prudynt-config set stream0.width "$sc_w" >/dev/null 2>&1 || true
				prudynt-config set stream0.height "$sc_h" >/dev/null 2>&1 || true
				prudynt-config set stream1.buffers "$sc_s1buf" >/dev/null 2>&1 || true
			fi
		fi
		if [ -n "$sc_br" ]; then
			[ "$sc_br" != "$(conf_get "$UI_CONF" "stream_bitrate" "2560")" ] && sc_restart=1
			conf_set "$UI_CONF" "stream_bitrate" "$sc_br"
			if [ -z "$ROOT" ] && command -v prudynt-config >/dev/null 2>&1; then
				prudynt-config set stream0.bitrate "$sc_br" >/dev/null 2>&1 || true
			fi
		fi
		if [ -n "$sc_fps" ]; then
			[ "$sc_fps" != "$(conf_get "$UI_CONF" "stream_fps" "15")" ] && sc_restart=1
			conf_set "$UI_CONF" "stream_fps" "$sc_fps"
			if [ -z "$ROOT" ] && command -v prudynt-config >/dev/null 2>&1; then
				prudynt-config set stream0.fps "$sc_fps" >/dev/null 2>&1 || true
				prudynt-config set stream0.gop "$sc_fps" >/dev/null 2>&1 || true
				prudynt-config set stream0.max_gop "$sc_fps" >/dev/null 2>&1 || true
				prudynt-config set stream1.fps "$sc_fps" >/dev/null 2>&1 || true
				prudynt-config set stream1.gop "$sc_fps" >/dev/null 2>&1 || true
				prudynt-config set stream1.max_gop "$sc_fps" >/dev/null 2>&1 || true
			fi
		fi
		iq_json=""
		for _iqk in brightness contrast saturation sharpness; do
			_iqv=$(form_get "$_iqk")
			if [ -n "$_iqv" ]; then
				conf_set "$UI_CONF" "isp_${_iqk}" "$_iqv"
				if [ -z "$ROOT" ] && command -v prudynt-config >/dev/null 2>&1; then
					prudynt-config set "image.${_iqk}" "$_iqv" >/dev/null 2>&1 || true
				fi
				iq_json="${iq_json:+${iq_json},}\"${_iqk}\":${_iqv}"
			fi
		done
		if [ -z "$ROOT" ] && [ -n "$iq_json" ] && command -v prudyntctl >/dev/null 2>&1; then
			printf '{"image":{%s}}\n' "$iq_json" | prudyntctl json - >/dev/null 2>&1 || true
		fi
		if [ -z "$ROOT" ] && [ "$sc_restart" = "1" ] && [ -x /etc/init.d/S31prudynt ]; then
			(sleep 1; /etc/init.d/S31prudynt restart >/dev/null 2>&1) </dev/null >/dev/null 2>&1 &
		fi
		send_json "{\"ok\":true,\"restarting\":$([ "$sc_restart" = "1" ] && echo true || echo false),\"msg\":\"Stream and ISP settings applied\"}"
		;;

	/api/ota/status)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		if [ -x "$APPFLASH" ]; then
			out=$("$APPFLASH" status 2>/dev/null) && send_json "$out"
		fi
		send_json '{"ok":true,"firmware":"wyze-bulbcam-thingino v1.0","platform":"wyze-bulbcam-t41nq","status":"Healthy (GPL Thingino SquashFS)","bootloader_protected":true}'
		;;

	/api/ota/flash)
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		[ -x "$APPFLASH" ] || send_err "appflash_unavailable" "500 Internal Server Error"
		cfm=$(form_get "confirm")
		if [ "$cfm" != "FLASH" ]; then
			send_err "confirm_required" "400 Bad Request"
		fi
		wd=$(form_get "wipe_data")
		set -- flash "${ROOT}/tmp/ota-upload.bin" --background
		[ "$wd" = "1" ] || [ "$wd" = "true" ] && set -- "$@" --wipe-data
		out=$("$APPFLASH" "$@" 2>/dev/null) || {
			[ -n "$out" ] && send_json "$out" "400 Bad Request"
			send_err "flash_failed"
		}
		send_json "$out"
		;;

	/api/usb/storage)
		[ -x "$USB_SDCARD" ] || send_err "usb_sdcard_unavailable" "500 Internal Server Error"
		if [ "$METHOD" = "GET" ]; then
			out=$("$USB_SDCARD" status 2>/dev/null) || send_err "usb_sdcard_failed" "500 Internal Server Error"
			send_json "$out"
		fi
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		act=$(form_get "action")
		[ -n "$act" ] || act="mode"
		case "$act" in
			mode)
				m=$(form_get "mode")
				out=$("$USB_SDCARD" mode "$m" 2>/dev/null) || {
					[ -n "$out" ] && send_json "$out" "400 Bad Request"
					send_err "invalid_mode"
				}
				send_json "$out"
				;;
			export)
				acc=$(form_get "access")
				[ -n "$acc" ] || acc="rw"
				out=$("$USB_SDCARD" export "$acc" 2>/dev/null) || {
					[ -n "$out" ] && send_json "$out" "400 Bad Request"
					send_err "export_failed"
				}
				send_json "$out"
				;;
			ramdisk)
				sz=$(form_get "size_mb")
				[ -n "$sz" ] || sz="20"
				out=$("$USB_SDCARD" ramdisk "$sz" 2>/dev/null) || {
					[ -n "$out" ] && send_json "$out" "400 Bad Request"
					send_err "ramdisk_failed"
				}
				send_json "$out"
				;;
			ramdisk_off)
				out=$("$USB_SDCARD" ramdisk-off 2>/dev/null) || {
					[ -n "$out" ] && send_json "$out" "400 Bad Request"
					send_err "ramdisk_off_failed"
				}
				send_json "$out"
				;;
			mount)
				out=$("$USB_SDCARD" mount 2>/dev/null) || {
					[ -n "$out" ] && send_json "$out" "400 Bad Request"
					send_err "mount_failed"
				}
				send_json "$out"
				;;
			flash)
				cfm=$(form_get "confirm")
				if [ "$cfm" != "FLASH" ]; then
					send_err "confirm_required" "400 Bad Request"
				fi
				img=$(form_get "image")
				[ -n "$img" ] || img="auto"
				valid_image_name "$img" || send_err "invalid_image_name"
				if form_has "full"; then
					fl=$(form_get "full")
					if [ "$fl" = "1" ] || [ "$fl" = "true" ]; then
						send_err "full_flash_cli_only" "403 Forbidden"
					fi
				fi
				wd=$(form_get "wipe_data")
				set -- flash "$img" --background
				[ "$wd" = "1" ] || [ "$wd" = "true" ] && set -- "$@" --wipe-data
				out=$("$USB_SDCARD" "$@" 2>/dev/null) || {
					[ -n "$out" ] && send_json "$out" "400 Bad Request"
					send_err "flash_failed"
				}
				send_json "$out"
				;;
			*)
				send_err "invalid_action"
				;;
		esac
		;;

	/api/hwprobe)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		out=$("$BULBCTL" probe 2>/dev/null) || send_err "bulbctl_unavailable" "500 Internal Server Error"
		send_json "$out"
		;;

	/api/debug)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		up=0; [ -r /proc/uptime ] && up=$(awk '{printf "%d", $1}' /proc/uptime)
		mem="unknown"; mem_kb=0
		if [ -r /proc/meminfo ]; then
			mem_kb=$(awk '/^MemAvailable:/ {a=$2} /^MemFree:/ {f=$2} END {print (a!="" ? a : (f!="" ? f : 0))}' /proc/meminfo)
			[ -n "$mem_kb" ] && [ "$mem_kb" -gt 0 ] 2>/dev/null && mem="${mem_kb} kB" || mem_kb=0
		fi
		rssi="null"
		if [ -z "$ROOT" ] && [ -r /proc/net/wireless ]; then
			_rv=$(awk 'NR>2 && $1~/wlan0:/ { gsub(/\./,"",$4); print $4; exit }' /proc/net/wireless 2>/dev/null || true)
			if printf '%s' "$_rv" | awk '/^-?[0-9]+$/ { ok=1 } END { exit (ok ? 0 : 1) }'; then
				rssi="$_rv"
			fi
		fi
		send_json "{\"ok\":true,\"platform\":\"wyze-bulbcam-t41nq\",\"uptime_sec\":$up,\"uptime_s\":$up,\"mem_available\":\"$(json_esc "$mem")\",\"mem_free_kb\":$mem_kb,\"wifi_rssi_dbm\":$rssi,\"dns_policy\":\"local_dhcp_only\",\"vendor_cloud\":\"removed\"}"
		;;

	/api/setup/info)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		name=$(conf_get "$UI_CONF" "name" "Wyze Bulb Cam")
		nets_json="[]"
		if [ -x "$WIFI_APPLY" ]; then
			scan_out=$("$WIFI_APPLY" scan 2>/dev/null || true)
			ext=$(printf '%s' "$scan_out" | sed -n 's/.*"networks":\(\[.*\]\)}/\1/p')
			[ -n "$ext" ] && nets_json="$ext"
		fi
		hn=$(hostname 2>/dev/null || echo "wyze-bulbcam")
		send_json "{\"ok\":true,\"name\":\"$(json_esc "$name")\",\"hostname\":\"$(json_esc "$hn")\",\"firmware\":\"wyze-bulbcam-thingino v1.0\",\"networks\":$nets_json}"
		;;

	/api/setup)
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		ssid=$(form_get "ssid")
		pass=$(form_get "pass")
		name=$(form_get "name")
		auser=$(form_get "admin_user")
		[ -n "$auser" ] || auser="admin"
		apw=$(form_get "admin_pass")
		tzn=$(form_get "tz_name")
		tzp=$(form_get "tz_posix")
		fcs=$(form_get "fc_server")
		if [ -n "$ssid" ]; then
			has_cntrl "$ssid" && send_err "invalid_ssid"
		fi
		if [ -n "$pass" ]; then
			has_cntrl "$pass" && send_err "invalid_passphrase"
		fi
		if [ -n "$name" ]; then
			has_cntrl "$name" && send_err "invalid_name"
		fi
		if [ -n "$apw" ]; then
			valid_user_str "$auser" || send_err "invalid_username"
			has_cntrl "$apw" && send_err "invalid_password_chars"
			[ "${#apw}" -ge 8 ] && [ "${#apw}" -le 64 ] || send_err "password_length_8_to_64"
		fi
		if [ -n "$tzn" ]; then
			valid_tz_name "$tzn" || send_err "invalid_timezone"
		fi
		if [ -n "$tzp" ]; then
			valid_tz_posix "$tzp" || send_err "invalid_tz_posix"
		fi
		if [ -n "$fcs" ]; then
			has_cntrl "$fcs" && send_err "invalid_fusscam_server"
		fi
		# Apply Wi-Fi first (validates SSID & passphrase before mutating other settings)
		wifi_resp=""
		skip_uhttpd="0"
		if [ -n "$ssid" ]; then
			[ -x "$WIFI_APPLY" ] || send_err "wifi_apply_unavailable" "500 Internal Server Error"
			wifi_resp=$("$WIFI_APPLY" connect "$ssid" "$pass" --background 2>/dev/null) || {
				[ -n "$wifi_resp" ] && send_json "$wifi_resp" "400 Bad Request"
				send_err "wifi_connect_failed"
			}
			skip_uhttpd="1"
		fi
		if [ -n "$name" ]; then
			conf_set "$UI_CONF" "name" "$name"
			hn_clean=$(sanitize_hostname "$name")
			if [ -z "$ROOT" ] && [ -n "$hn_clean" ]; then
				printf '%s\n' "$hn_clean" > /etc/hostname 2>/dev/null || true
				hostname "$hn_clean" 2>/dev/null || true
				sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$hn_clean/" /etc/hosts 2>/dev/null || true
			fi
		fi
		if [ -n "$apw" ]; then
			apply_admin_auth "$auser" "$apw" "1" "$skip_uhttpd"
		fi
		if [ -n "$tzn" ]; then
			conf_set "$UI_CONF" "tz_name" "$tzn"
			mkdir -p "${ROOT}/etc"
			printf '%s\n' "$tzn" > "${ROOT}/etc/timezone"
			[ -z "$ROOT" ] && command -v timectl >/dev/null 2>&1 && timectl set-timezone --source user "$tzn" >/dev/null 2>&1 || true
		fi
		[ -n "$tzp" ] && apply_tz_posix "$tzp"
		if [ -n "$fcs" ] && [ -x "$FUSSLINK" ]; then
			case "$fcs" in
				"https://fuss-cam.us")
					"$FUSSLINK" set --conf "$FL_CONF" --status "$FL_STATUS" --enabled 0 --server "$fcs" >/dev/null 2>&1 || true
					;;
				https://*)
					"$FUSSLINK" set --conf "$FL_CONF" --status "$FL_STATUS" --enabled 0 --server "$fcs" --allow-custom-server >/dev/null 2>&1 || true
					;;
			esac
		fi
		hn_now=$(hostname 2>/dev/null || echo "wyze-bulbcam")
		send_json "{\"ok\":true,\"ssid\":\"$(json_esc "$ssid")\",\"hostname\":\"$(json_esc "$hn_now")\",\"msg\":\"Setup saved — connecting to Wi-Fi (Fuss-Cam remains air-gapped until enabled)\"}"
		;;

	/api/adopt)
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		mkdir -p "${ROOT}/tmp"
		_adlock="${ROOT}/tmp/adopt.lock"
		if ! mkdir "$_adlock" 2>/dev/null; then
			usleep 200000 2>/dev/null || sleep 1
			_alp=""
			[ -r "$_adlock/pid" ] && IFS= read -r _alp < "$_adlock/pid" 2>/dev/null || true
			if [ -n "$_alp" ] && kill -0 "$_alp" 2>/dev/null; then
				send_err "adopt_in_progress" "409 Conflict"
			fi
			rm -rf "$_adlock"
			mkdir "$_adlock" 2>/dev/null || send_err "adopt_in_progress" "409 Conflict"
		fi
		printf '%s\n' "$$" > "$_adlock/pid"
		trap 'rm -rf "$_adlock"' EXIT HUP INT TERM PIPE
		if is_managed; then
			_prev=$(conf_get "$ADOPT_CONF" "nvr_host" "")
			[ -n "$_prev" ] || _prev=$(conf_get "$ADOPT_CONF" "nvr_ip" "NVR")
			send_json "{\"ok\":false,\"error\":\"already_adopted\",\"msg\":\"Already adopted by $(json_esc "$_prev")\"}" "409 Conflict"
		fi
		a_host=$(form_get "nvr_host")
		if [ -z "$a_host" ] || [ "${#a_host}" -gt 64 ]; then
			send_err "invalid_nvr_host"
		fi
		case "$a_host" in *[!A-Za-z0-9._:-]*) send_err "invalid_nvr_host" ;; esac
		a_ip=$(form_get "nvr_ip")
		if [ -z "$a_ip" ]; then
			a_ip="${REMOTE_ADDR:-}"
			case "$a_ip" in
				::ffff:*|::FFFF:*) a_ip="${a_ip#*:ffff:}"; a_ip="${a_ip#*:FFFF:}" ;;
			esac
		fi
		[ -n "$a_ip" ] || a_ip="10.10.20.1"
		valid_ip_strict "$a_ip" || send_err "invalid_nvr_ip"
		a_user=$(form_get "admin_user")
		[ -n "$a_user" ] || a_user=$(conf_get "$AUTH_CONF" "admin_user" "admin")
		valid_user_str "$a_user" || send_err "invalid_admin_user"
		a_pass=$(form_get "admin_pass")
		if [ -n "$a_pass" ]; then
			has_cntrl "$a_pass" && send_err "invalid_admin_pass"
			case "$a_pass" in *" "*) send_err "invalid_admin_pass" ;; esac
			[ "${#a_pass}" -ge 8 ] && [ "${#a_pass}" -le 64 ] || send_err "invalid_admin_pass"
		elif ! auth_is_enabled || [ "$(conf_get "$UI_CONF" "rtsp_auth_required" "0")" != "1" ]; then
			send_err "admin_pass_required"
		fi
		a_name=$(form_get "name")
		if [ -n "$a_name" ]; then
			has_cntrl "$a_name" && send_err "invalid_name"
			[ "${#a_name}" -le 32 ] || send_err "invalid_name"
		fi
		a_ntp=$(form_get "ntp")
		if [ -n "$a_ntp" ]; then
			valid_ntp_host "$a_ntp" || send_err "invalid_ntp"
		fi
		a_tz=$(form_get "tz")
		if [ -n "$a_tz" ]; then
			valid_tz_posix "$a_tz" || send_err "invalid_tz"
		fi
		a_since=$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || echo "2026-01-01T00:00:00Z")
		eff_nm="${a_name:-$(conf_get "$UI_CONF" "name" "Wyze Bulb Cam")}"
		eff_mac=$(get_wlan_mac)
		mkdir -p "$(dirname "$ADOPT_CONF")"
		_adtmp="${ADOPT_CONF}.tmp.$$"
		cat > "$_adtmp" <<EOF || { rm -f "$_adtmp"; send_err "adopt_persist_failed" "500 Internal Server Error"; }
managed=1
nvr_host=${a_host}
nvr_ip=${a_ip}
name=${eff_nm}
managed_since=${a_since}
EOF
		mv -f "$_adtmp" "$ADOPT_CONF" || { rm -f "$_adtmp"; send_err "adopt_persist_failed" "500 Internal Server Error"; }
		if ! write_adopted_splash "$a_host" "$eff_nm" "$eff_mac" "$a_since"; then
			rm -f "$ADOPT_CONF"
			send_err "adopt_splash_failed" "500 Internal Server Error"
		fi
		if [ -n "$a_pass" ]; then
			if ! apply_admin_auth "$a_user" "$a_pass" "1" "0" "0"; then
				rm -f "$ADOPT_CONF"
				restore_webui_index
				send_err "adopt_auth_failed" "500 Internal Server Error"
			fi
		else
			# Already authenticated camera adopted without rotating password: strip /index.html Basic Auth so splash renders directly, disable SSH
			if [ -f "$HTTPD_CONF" ] && grep -q '^/index\.html:' "$HTTPD_CONF" 2>/dev/null; then
				_htmp="${HTTPD_CONF}.tmp.$$"
				( umask 077; grep -v '^/index\.html:' "$HTTPD_CONF" > "$_htmp" || : > "$_htmp" )
				chmod 0600 "$_htmp" 2>/dev/null || true
				mv -f "$_htmp" "$HTTPD_CONF"
			fi
			[ -x "$SSH_CTL" ] && "$SSH_CTL" off >/dev/null 2>&1 || true
			if [ -z "$ROOT" ] && [ -x /etc/init.d/S60uhttpd ]; then
				spawn_bg_service /etc/init.d/S60uhttpd
			fi
		fi
		if [ -n "$a_name" ]; then
			conf_set "$UI_CONF" "name" "$a_name"
			_hn=$(sanitize_hostname "$a_name")
			if [ -z "$ROOT" ] && [ -n "$_hn" ]; then
				printf '%s\n' "$_hn" > /etc/hostname 2>/dev/null || true
				hostname "$_hn" 2>/dev/null || true
				sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$_hn/" /etc/hosts 2>/dev/null || true
			fi
		fi
		[ -n "$a_ntp" ] && apply_ntp_server "$a_ntp"
		[ -n "$a_tz" ] && apply_tz_posix "$a_tz"
		_sc0=$(conf_get "$UI_CONF" "rtsp_ch0" "ch0")
		_sc1=$(conf_get "$UI_CONF" "rtsp_ch1" "ch1")
		send_json "{\"ok\":true,\"managed\":true,\"restarting\":true,\"nvr_host\":\"$(json_esc "$a_host")\",\"nvr_ip\":\"$(json_esc "$a_ip")\",\"managed_since\":\"$(json_esc "$a_since")\",\"name\":\"$(json_esc "$eff_nm")\",\"streams\":{\"hd\":\"/$(json_esc "$_sc0")\",\"sd\":\"/$(json_esc "$_sc1")\"}}"
		;;

	/api/unadopt)
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		mkdir -p "${ROOT}/tmp"
		_adlock="${ROOT}/tmp/adopt.lock"
		if ! mkdir "$_adlock" 2>/dev/null; then
			usleep 200000 2>/dev/null || sleep 1
			_alp=""
			[ -r "$_adlock/pid" ] && IFS= read -r _alp < "$_adlock/pid" 2>/dev/null || true
			if [ -n "$_alp" ] && kill -0 "$_alp" 2>/dev/null; then
				send_err "adopt_in_progress" "409 Conflict"
			fi
			rm -rf "$_adlock"
			mkdir "$_adlock" 2>/dev/null || send_err "adopt_in_progress" "409 Conflict"
		fi
		printf '%s\n' "$$" > "$_adlock/pid"
		trap 'rm -rf "$_adlock"' EXIT HUP INT TERM PIPE
		if ! is_managed; then
			send_json '{"ok":false,"error":"not_managed","msg":"Camera is not in managed mode"}' "409 Conflict"
		fi
		_ca=$(form_get "clear_auth")
		_ca_bool="false"
		rm -f "$ADOPT_CONF"
		restore_webui_index
		if [ "$_ca" = "1" ] || [ "$_ca" = "true" ]; then
			_ca_bool="true"
			clear_admin_auth 1
		else
			if [ -f "$HTTPD_CONF" ] && ! grep -q '^/index\.html:' "$HTTPD_CONF" 2>/dev/null; then
				_line=$(awk -F: '$1=="/docs.html"{print "/index.html:" $2 ":" $3; exit}' "$HTTPD_CONF" 2>/dev/null || true)
				if [ -n "$_line" ]; then
					_htmp="${HTTPD_CONF}.tmp.$$"
					( umask 077; cat "$HTTPD_CONF" > "$_htmp"; printf '%s\n' "$_line" >> "$_htmp" )
					chmod 0600 "$_htmp" 2>/dev/null || true
					mv -f "$_htmp" "$HTTPD_CONF"
				fi
			fi
			if [ -z "$ROOT" ] && [ -x /etc/init.d/S60uhttpd ]; then
				spawn_bg_service /etc/init.d/S60uhttpd
			fi
		fi
		send_json "{\"ok\":true,\"managed\":false,\"restarting\":true,\"auth_cleared\":${_ca_bool}}"
		;;

	/api/reboot)
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		if [ -z "$ROOT" ]; then
			( sleep 2; sync; reboot ) </dev/null >/dev/null 2>&1 &
		fi
		send_json '{"ok":true,"msg":"Reboot scheduled"}'
		;;

	/api/factory_reset)
		[ "$METHOD" = "POST" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		cfm=$(form_get "confirm")
		if [ "$cfm" != "RESET" ]; then
			send_err "confirm_required" "400 Bad Request"
		fi
		if [ -x "$RESET_BIN" ]; then
			"$RESET_BIN" --delayed >/dev/null 2>&1 || send_err "reset_failed" "500 Internal Server Error"
		fi
		send_json '{"ok":true,"msg":"Factory reset scheduled"}'
		;;

	*)
		send_err "not_found" "404 Not Found"
		;;
esac
