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
UI_CONF="${ROOT}/etc/wyze-bulb-ui.conf"
WIFI_CONF="${ROOT}/etc/wyze-bulb-wifi.conf"
SSH_CONF="${ROOT}/etc/wyze-bulb-ssh.conf"
SSH_KEYS="${ROOT}/root/.ssh/authorized_keys"
FL_CONF="${ROOT}/etc/fusslink.conf"
FL_STATUS="${ROOT}/run/fusslink/status"
FL_CA="${ROOT}/etc/fusslink_ca.pem"
EVENTS_FILE="${ROOT}/run/fusslink/events.jsonl"
THINGINO_JSON="${ROOT}/etc/thingino.json"

METHOD="${REQUEST_METHOD:-GET}"
URI="${REQUEST_URI:-/api/status}"
PATH_ONLY="${URI%%\?*}"

json_esc() {
	printf '%s' "$1" | awk '{
		gsub(/\\/, "\\\\");
		gsub(/"/, "\\\"");
		gsub(/\r/, "");
		gsub(/\t/, "\\t");
		printf "%s", (NR>1 ? "\\n" : "") $0;
	}'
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

# Enforce CSRF protection on every mutating POST request:
# Accept non-simple custom header (`X-CCTV-Request: 1` or `X-API-Key: cctv-csrf-1`,
# both exported by uhttpd and blocked from cross-origin HTML forms/simple requests)
# OR browser-enforced same-origin `Origin` matching `Host`.
if [ "$METHOD" = "POST" ] || [ "$METHOD" = "DELETE" ]; then
	_csrf_ok=0
	[ "${HTTP_X_CCTV_REQUEST:-}" = "1" ] && _csrf_ok=1
	[ "${HTTP_X_API_KEY:-}" = "cctv-csrf-1" ] && _csrf_ok=1
	if [ "$_csrf_ok" -eq 0 ] && [ -n "${HTTP_ORIGIN:-}" ] && [ -n "${HTTP_HOST:-}" ]; then
		case "$HTTP_ORIGIN" in
			"http://${HTTP_HOST}"|"https://${HTTP_HOST}") _csrf_ok=1 ;;
		esac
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
	up_tmp="${ROOT}/tmp/ota-upload.bin.part.$$"
	up_dst="${ROOT}/tmp/ota-upload.bin"
	head -c "$CLEN" > "$up_tmp" 2>/dev/null || {
		rm -f "$up_tmp"
		send_err "upload_read_failed" "500 Internal Server Error"
	}
	mv -f "$up_tmp" "$up_dst"
	out=$("$APPFLASH" verify "$up_dst" 2>/dev/null) || {
		rm -f "$up_dst"
		[ -n "$out" ] && send_json "$out" "400 Bad Request"
		send_err "invalid_firmware_image"
	}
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
	mkdir -p "${ROOT}/etc/models"
	m_tmp="${ROOT}/etc/models/tinydet.mars.part.$$"
	m_dst="${ROOT}/etc/models/tinydet.mars"
	head -c "$CLEN" > "$m_tmp" 2>/dev/null || {
		rm -f "$m_tmp"
		send_err "upload_read_failed" "500 Internal Server Error"
	}
	magic="$(head -c 4 "$m_tmp" 2>/dev/null || true)"
	if [ "$magic" != "MARS" ]; then
		rm -f "$m_tmp"
		send_err "invalid_mars_magic" "400 Bad Request"
	fi
	mv -f "$m_tmp" "$m_dst"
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
			rm -f "${TALK_DIR}"/talk_*.pcm 2>/dev/null || true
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
	t_seq=$(awk 'BEGIN{srand(); printf "%d", int(rand()*89999+10000)}')
	t_file="${TALK_DIR}/talk_$(date +%s 2>/dev/null || echo 0)_$$_${t_seq}.pcm"
	head -c "$CLEN" > "$t_file" 2>/dev/null || {
		rm -f "$t_file"
		send_err "audio_read_failed" "500 Internal Server Error"
	}
	# Keep at most 8 newest chunk files so /tmp RAM never grows during long sessions
	old_idx=0
	for f in $(ls -1t "${TALK_DIR}"/talk_*.pcm 2>/dev/null); do
		old_idx=$((old_idx + 1))
		[ "$old_idx" -gt 8 ] && rm -f "$f" 2>/dev/null || true
	done
	t_url="$t_file"
	[ -n "$ROOT" ] && t_url="${t_file#"$ROOT"}"
	t_cmd="PLAY url=${t_url} format=pcm rate=${t_rate} append=${t_app}"
	if [ -p "$TALK_FIFO" ]; then
		timeout 2 sh -c 'printf "%s\n" "$1" > "$2"' _ "$t_cmd" "$TALK_FIFO" 2>/dev/null || send_err "audio_fifo_timeout" "504 Gateway Timeout"
	else
		printf '%s\n' "$t_cmd" >> "$TALK_FIFO" 2>/dev/null || send_err "audio_fifo_write_failed" "500 Internal Server Error"
	fi
	send_json "{\"ok\":true,\"bytes\":$CLEN,\"rate\":$t_rate,\"queued\":true}"
fi

# Read bounded POST body (max 16 KiB)
BODY=""
if [ "$METHOD" = "POST" ] || [ "$METHOD" = "DELETE" ]; then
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

# Check whether a form key is present (even if empty)
form_has() {
	printf '%s' "$BODY" | awk -v k="$1" '
		BEGIN { RS="&"; found=0 }
		{
			idx = index($0, "=")
			if (idx > 0 && substr($0, 1, idx - 1) == k) { found=1; exit }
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
	printf '%s=%s\n' "$key" "$clean_val" >> "$tmp"
	mv -f "$tmp" "$file"
}

pw_is_set() {
	[ -f "$PW_MARKER" ]
}

require_pw_for_fusscam() {
	if ! pw_is_set; then
		send_json '{"ok":false,"error":"admin_password_required","msg":"Set an admin password before enabling or pairing Fuss-Cam Cloud."}' "403 Forbidden"
	fi
}

case "$PATH_ONLY" in
	/api/status)
		name=$(conf_get "$UI_CONF" "name" "Wyze Bulb Cam")
		osd=$(conf_get "$UI_CONF" "osd_label" "")
		hflip=$(conf_get "$UI_CONF" "hflip" "0")
		vflip=$(conf_get "$UI_CONF" "vflip" "0")
		pw_set="false"; pw_is_set && pw_set="true"
		fl_en="false"
		[ -f "$FL_CONF" ] && grep -q '^enabled=1$' "$FL_CONF" 2>/dev/null && fl_en="true"
		up=0
		[ -r /proc/uptime ] && up=$(awk '{printf "%d", $1}' /proc/uptime)
		send_json "{\"ok\":true,\"name\":\"$(json_esc "$name")\",\"osd_label\":\"$(json_esc "$osd")\",\"hflip\":$([ "$hflip" = "1" ] && echo true || echo false),\"vflip\":$([ "$vflip" = "1" ] && echo true || echo false),\"device_class\":\"lightbulb\",\"platform\":\"wyze-bulbcam-t41nq\",\"firmware\":\"wyze-bulbcam-thingino v1.0\",\"admin_password_set\":$pw_set,\"fusslink_enabled\":$fl_en,\"uptime_sec\":$up}"
		;;

	/api/hw)
		if [ "$METHOD" = "GET" ]; then
			out=$("$BULBCTL" status 2>/dev/null) || send_err "bulbctl_unavailable" "500 Internal Server Error"
			send_json "$out"
		fi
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
		fi
		if [ -n "$ir" ]; then
			"$BULBCTL" ir "$ir" >/dev/null 2>&1 || send_err "invalid_ir_mode"
		fi
		if [ -n "$led" ]; then
			"$BULBCTL" led "$led" >/dev/null 2>&1 || send_err "invalid_front_led"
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
			hflip=$(conf_get "$UI_CONF" "hflip" "0")
			vflip=$(conf_get "$UI_CONF" "vflip" "0")
			backend=$(conf_get "$UI_CONF" "bulb_backend" "pwm")
			pwm_ch=$(conf_get "$UI_CONF" "pwm_channel" "1")
			en_gpio=$(conf_get "$UI_CONF" "enable_gpio" "79")
			dhcp=$(conf_get "$UI_CONF" "dhcp" "1")
			ip=$(conf_get "$UI_CONF" "ip" "")
			mask=$(conf_get "$UI_CONF" "mask" "255.255.255.0")
			gw=$(conf_get "$UI_CONF" "gw" "")
			dns=$(conf_get "$UI_CONF" "dns" "")
			send_json "{\"ok\":true,\"name\":\"$(json_esc "$name")\",\"osd_label\":\"$(json_esc "$osd")\",\"hflip\":$([ "$hflip" = "1" ] && echo true || echo false),\"vflip\":$([ "$vflip" = "1" ] && echo true || echo false),\"bulb_backend\":\"$(json_esc "$backend")\",\"pwm_channel\":$pwm_ch,\"enable_gpio\":$en_gpio,\"dhcp\":$([ "$dhcp" = "1" ] && echo true || echo false),\"ip\":\"$(json_esc "$ip")\",\"mask\":\"$(json_esc "$mask")\",\"gw\":\"$(json_esc "$gw")\",\"dns\":\"$(json_esc "$dns")\"}"
		fi
		# Validate optional network settings first so invalid IPv4 never partially mutates config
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
			conf_set "$UI_CONF" "name" "$nm"
			hn_clean=$(printf '%s' "$nm" | tr ' ' '-' | tr -cd 'a-zA-Z0-9.-')
			if [ -z "$ROOT" ] && [ -n "$hn_clean" ]; then
				printf '%s\n' "$hn_clean" > /etc/hostname 2>/dev/null || true
				hostname "$hn_clean" 2>/dev/null || true
				sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$hn_clean/" /etc/hosts 2>/dev/null || true
			fi
		fi
		if form_has "osd_label"; then
			conf_set "$UI_CONF" "osd_label" "$(form_get "osd_label")"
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
		act=$(form_get "action")
		[ -n "$act" ] || act="set"
		en=$(form_get "enabled")
		srv=$(form_get "server")
		lbl=$(form_get "label")
		str=$(form_get "stream")
		custom_srv=""
		case "$srv" in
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
		ssid=$(form_get "ssid")
		pass=$(form_get "pass")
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
		tzn=$(form_get "tz_name")
		tzp=$(form_get "tz_posix")
		ntp=$(form_get "ntp")
		if [ -n "$tzn" ]; then
			conf_set "$UI_CONF" "tz_name" "$tzn"
			mkdir -p "${ROOT}/etc"
			printf '%s\n' "$tzn" > "${ROOT}/etc/timezone"
		fi
		if [ -n "$tzp" ]; then
			mkdir -p "${ROOT}/etc"
			printf '%s\n' "$tzp" > "${ROOT}/etc/TZ"
		fi
		if [ -n "$ntp" ]; then
			conf_set "$UI_CONF" "ntp" "$ntp"
		fi
		if [ -z "$ROOT" ]; then
			if command -v timectl >/dev/null 2>&1; then
				[ -n "$tzn" ] && timectl set-timezone --source user "$tzn" >/dev/null 2>&1 || true
				[ -n "$ntp" ] && timectl set-ntp "$ntp" --source user >/dev/null 2>&1 || true
				( timectl sync >/dev/null 2>&1 || true ) </dev/null >/dev/null 2>&1 &
			fi
		fi
		send_json '{"ok":true,"msg":"Time zone & NTP updated"}'
		;;

	/api/password)
		pw=$(form_get "password")
		if [ "${#pw}" -lt 8 ] || [ "${#pw}" -gt 64 ]; then
			send_err "password_length_8_to_64"
		fi
		mkdir -p "$(dirname "$PW_MARKER")"
		if [ -z "$ROOT" ] && command -v chpasswd >/dev/null 2>&1; then
			printf 'root:%s\n' "$pw" | chpasswd -c sha512 >/dev/null 2>&1 || true
		fi
		umask 077
		printf '1\n' > "$PW_MARKER"
		# Automatically enable Dropbear SSH once root password is set (can still be turned off manually)
		if [ -x "$SSH_CTL" ]; then
			"$SSH_CTL" on >/dev/null 2>&1 || true
		fi
		send_json '{"ok":true,"admin_password_set":true,"ssh_enabled":true}'
		;;

	/api/ssh)
		[ -x "$SSH_CTL" ] || send_err "ssh_ctl_unavailable" "500 Internal Server Error"
		if [ "$METHOD" = "GET" ]; then
			out=$("$SSH_CTL" status 2>/dev/null) || send_err "ssh_status_failed" "500 Internal Server Error"
			send_json "$out"
		fi
		en=$(form_get "enabled")
		if [ "$en" = "1" ] || [ "$en" = "true" ]; then
			"$SSH_CTL" on >/dev/null 2>&1 || send_err "ssh_enable_failed"
		else
			"$SSH_CTL" off >/dev/null 2>&1 || send_err "ssh_disable_failed"
		fi
		if form_has "authorized_keys"; then
			keys=$(form_get "authorized_keys")
			"$SSH_CTL" set-keys "$keys" >/dev/null 2>&1 || send_err "ssh_keys_failed"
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

	/api/snapshot.jpg)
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
			for snap_ch in $snap_chs; do
				tmp_snap="/tmp/snap.$$"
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
		if [ -s "$EVENTS_FILE" ]; then
			evs=$(tail -n 20 "$EVENTS_FILE" | awk 'NF { printf "%s%s", (c++?",":""), $0 }')
			send_json "{\"ok\":true,\"events\":[$evs]}"
		fi
		send_json '{"ok":true,"events":[]}'
		;;

	/api/ai/live)
		[ "$METHOD" = "GET" ] || send_err "method_not_allowed" "405 Method Not Allowed"
		ai_rdir="${ROOT}/run/wyze-ai"
		mkdir -p "$ai_rdir" 2>/dev/null || true
		ai_now=$(date +%s 2>/dev/null || echo 0)
		printf '%s\n' "$ai_now" > "${ai_rdir}/live_viewer" 2>/dev/null || true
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
		send_json "{\"ok\":true,\"enabled\":$ai_en,\"running\":$ai_run,\"live_boost\":true,\"interval_sec\":$ai_iv,\"server_ts\":$ai_now,\"last\":$ai_last}"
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
		[ -n "$ai_th" ] && set -- "$@" threshold "$ai_th"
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
			(sleep 1; /etc/init.d/S31prudynt restart >/dev/null 2>&1) >/dev/null 2>&1 &
		fi
		send_json "{\"ok\":true,\"restarting\":$([ "$sc_restart" = "1" ] && echo true || echo false),\"msg\":\"Stream and ISP settings applied\"}"
		;;

	/api/ota/status)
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
				wd=$(form_get "wipe_data")
				fl=$(form_get "full")
				set -- flash "$img" --background
				[ "$wd" = "1" ] || [ "$wd" = "true" ] && set -- "$@" --wipe-data
				[ "$fl" = "1" ] || [ "$fl" = "true" ] && set -- "$@" --full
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
		out=$("$BULBCTL" probe 2>/dev/null) || send_err "bulbctl_unavailable" "500 Internal Server Error"
		send_json "$out"
		;;

	/api/debug)
		up=0; [ -r /proc/uptime ] && up=$(awk '{printf "%d", $1}' /proc/uptime)
		mem="unknown"; [ -r /proc/meminfo ] && mem=$(awk '/^MemAvailable:/ {print $2 " kB"; exit}' /proc/meminfo)
		send_json "{\"ok\":true,\"platform\":\"wyze-bulbcam-t41nq\",\"uptime_sec\":$up,\"mem_available\":\"$(json_esc "$mem")\",\"dns_policy\":\"local_dhcp_only\",\"vendor_cloud\":\"removed\"}"
		;;

	/api/setup/info)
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
		ssid=$(form_get "ssid")
		pass=$(form_get "pass")
		name=$(form_get "name")
		apw=$(form_get "admin_pass")
		tzn=$(form_get "tz_name")
		tzp=$(form_get "tz_posix")
		fcs=$(form_get "fc_server")
		if [ -n "$apw" ]; then
			[ "${#apw}" -ge 8 ] && [ "${#apw}" -le 64 ] || send_err "password_length_8_to_64"
		fi
		# Apply Wi-Fi first (validates SSID & passphrase before mutating other settings)
		wifi_resp=""
		if [ -n "$ssid" ]; then
			[ -x "$WIFI_APPLY" ] || send_err "wifi_apply_unavailable" "500 Internal Server Error"
			wifi_resp=$("$WIFI_APPLY" connect "$ssid" "$pass" --background 2>/dev/null) || {
				[ -n "$wifi_resp" ] && send_json "$wifi_resp" "400 Bad Request"
				send_err "wifi_connect_failed"
			}
		fi
		if [ -n "$name" ]; then
			conf_set "$UI_CONF" "name" "$name"
			hn_clean=$(printf '%s' "$name" | tr ' ' '-' | tr -cd 'a-zA-Z0-9.-')
			if [ -z "$ROOT" ] && [ -n "$hn_clean" ]; then
				printf '%s\n' "$hn_clean" > /etc/hostname 2>/dev/null || true
				hostname "$hn_clean" 2>/dev/null || true
				sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$hn_clean/" /etc/hosts 2>/dev/null || true
			fi
		fi
		if [ -n "$apw" ]; then
			mkdir -p "$(dirname "$PW_MARKER")"
			if [ -z "$ROOT" ] && command -v chpasswd >/dev/null 2>&1; then
				printf 'root:%s\n' "$apw" | chpasswd -c sha512 >/dev/null 2>&1 || true
			fi
			umask 077
			printf '1\n' > "$PW_MARKER"
			if [ -x "$SSH_CTL" ]; then
				"$SSH_CTL" on >/dev/null 2>&1 || true
			fi
		fi
		if [ -n "$tzn" ]; then
			conf_set "$UI_CONF" "tz_name" "$tzn"
			mkdir -p "${ROOT}/etc"
			printf '%s\n' "$tzn" > "${ROOT}/etc/timezone"
			[ -z "$ROOT" ] && command -v timectl >/dev/null 2>&1 && timectl set-timezone --source user "$tzn" >/dev/null 2>&1 || true
		fi
		[ -n "$tzp" ] && { mkdir -p "${ROOT}/etc"; printf '%s\n' "$tzp" > "${ROOT}/etc/TZ"; }
		if [ -n "$fcs" ] && [ -x "$FUSSLINK" ]; then
			csrv=""
			case "$fcs" in
				"https://fuss-cam.us") ;;
				https://*) csrv="--allow-custom-server" ;;
			esac
			"$FUSSLINK" set --conf "$FL_CONF" --status "$FL_STATUS" --enabled 0 --server "$fcs" $csrv >/dev/null 2>&1 || true
		fi
		hn_now=$(hostname 2>/dev/null || echo "wyze-bulbcam")
		send_json "{\"ok\":true,\"ssid\":\"$(json_esc "$ssid")\",\"hostname\":\"$(json_esc "$hn_now")\",\"msg\":\"Setup saved — connecting to Wi-Fi (Fuss-Cam remains air-gapped until enabled)\"}"
		;;

	/api/reboot)
		if [ -z "$ROOT" ]; then
			( sleep 2; sync; reboot ) >/dev/null 2>&1 &
		fi
		send_json '{"ok":true,"msg":"Reboot scheduled"}'
		;;

	/api/factory_reset)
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
