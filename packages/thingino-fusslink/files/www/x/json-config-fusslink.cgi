#!/bin/sh
# shellcheck disable=SC1091,SC2018,SC2019,SC2329,SC3043

. /var/www/x/auth.sh
require_auth

DAEMON="/usr/bin/thingino-fusslink"
INIT_SCRIPT="/etc/init.d/S99fusslink"
CONF="/etc/fusslink.conf"
STATUS="/run/fusslink/status"
PIDFILE="/run/fusslink/pid"
THINGINO_JSON="/etc/thingino.json"
PRUDYNT_JSON="/run/prudynt.json"
[ -s "$PRUDYNT_JSON" ] || PRUDYNT_JSON="/etc/prudynt.json"

REQ_FILE=""
cleanup() {
	[ -n "$REQ_FILE" ] && rm -f "$REQ_FILE"
}
trap cleanup EXIT

json_escape() {
	printf '%s' "$1" | sed \
		-e 's/\\/\\\\/g' \
		-e 's/"/\\"/g' \
		-e "s/\r/\\r/g" \
		-e "s/\n/\\n/g"
}

send_json() {
	status="${2:-200 OK}"
	printf 'Status: %s\r\n' "$status"
	printf 'Content-Type: application/json\r\n'
	printf 'Cache-Control: no-store\r\n'
	printf 'Pragma: no-cache\r\n'
	printf 'Connection: close\r\n\r\n'
	printf '%s\n' "$1"
	exit 0
}

json_error() {
	code="${1:-400}"
	msg="$2"
	send_json "{\"ok\":false,\"error\":\"$(json_escape "$msg")\",\"code\":$code}" "${3:-400 Bad Request}"
}

strip_q() {
	case "$1" in
		"" | null) printf '' ;;
		*) printf '%s' "$1" | sed -e 's/^"//' -e 's/"$//' ;;
	esac
}

read_prudynt() {
	strip_q "$(jct "$PRUDYNT_JSON" get "$1" 2>/dev/null)"
}

emit_merged_response() {
	st_json="$1"
	[ -n "$st_json" ] || st_json=$("$DAEMON" status --conf "$CONF" --status "$STATUS" --thingino-json "$THINGINO_JSON" 2>/dev/null)
	[ -n "$st_json" ] || json_error 500 "thingino-fusslink status unavailable" "500 Internal Server Error"

	s0_fmt=$(read_prudynt "stream0.format")
	s1_fmt=$(read_prudynt "stream1.format")
	s0_ep=$(read_prudynt "stream0.rtsp_endpoint")
	s1_ep=$(read_prudynt "stream1.rtsp_endpoint")
	[ -n "$s0_fmt" ] || s0_fmt="H264"
	[ -n "$s1_fmt" ] || s1_fmt="H264"
	[ -n "$s0_ep" ] || s0_ep="ch0"
	[ -n "$s1_ep" ] || s1_ep="ch1"

	# Strip trailing '}' from st_json and append Prudynt codec/endpoint hints
	body=$(printf '%s' "$st_json" | tr -d '\r\n' | sed 's/}[[:space:]]*$//')
	merged=$(printf '%s,"stream0_format":"%s","stream1_format":"%s","stream0_endpoint":"%s","stream1_endpoint":"%s"}' \
		"$body" \
		"$(json_escape "$s0_fmt")" \
		"$(json_escape "$s1_fmt")" \
		"$(json_escape "$s0_ep")" \
		"$(json_escape "$s1_ep")")
	send_json "$merged"
}

sync_thingino_json() {
	en_bool="$1"
	lbl="$2"
	st="$3"
	[ -f "$THINGINO_JSON" ] || return 0
	jct "$THINGINO_JSON" set fusslink.enabled "$en_bool" >/dev/null 2>&1 || true
	[ -n "$lbl" ] && jct "$THINGINO_JSON" set fusslink.label "$lbl" >/dev/null 2>&1 || true
	[ -n "$st" ] && jct "$THINGINO_JSON" set fusslink.stream "$st" >/dev/null 2>&1 || true
}

case "${REQUEST_METHOD:-GET}" in
	GET)
		emit_merged_response ""
		;;
	POST)
		REQ_FILE=$(mktemp /tmp/fusslink-req.XXXXXX) || json_error 500 "temp file error" "500 Internal Server Error"
		if [ -n "${CONTENT_LENGTH:-}" ] && [ "$CONTENT_LENGTH" -gt 0 ] 2>/dev/null; then
			if [ "$CONTENT_LENGTH" -gt 8192 ] 2>/dev/null; then
				json_error 413 "Payload too large" "413 Payload Too Large"
			fi
			dd bs=1 count="$CONTENT_LENGTH" of="$REQ_FILE" 2>/dev/null
		else
			cat > "$REQ_FILE"
		fi

		action=$(strip_q "$(jct "$REQ_FILE" get action 2>/dev/null)")
		[ -n "$action" ] || action="save"

		mkdir -p /run/fusslink
		chmod 0700 /run/fusslink

		case "$action" in
			save)
				raw_en=$(strip_q "$(jct "$REQ_FILE" get enabled 2>/dev/null)")
				case "$(printf '%s' "$raw_en" | tr 'A-Z' 'a-z')" in
					1 | true | yes | on) en_num=1; en_bool="true" ;;
					0 | false | no | off) en_num=0; en_bool="false" ;;
					*) json_error 400 "Invalid enabled flag" ;;
				esac
				stream=$(strip_q "$(jct "$REQ_FILE" get stream 2>/dev/null)")
				[ -n "$stream" ] || stream="sd"
				case "$stream" in
					sd | hd) : ;;
					*) json_error 400 "Stream must be sd or hd" ;;
				esac
				label=$(strip_q "$(jct "$REQ_FILE" get label 2>/dev/null)")

				umask 077
				out=$("$DAEMON" set --conf "$CONF" --status "$STATUS" --pid "$PIDFILE" \
					--thingino-json "$THINGINO_JSON" \
					--enabled "$en_num" --stream "$stream" --label "$label" 2>/dev/null) || json_error 500 "Failed saving configuration" "500 Internal Server Error"
				sync_thingino_json "$en_bool" "$label" "$stream"
				if [ "$en_num" = "1" ]; then
					"$INIT_SCRIPT" reload >/dev/null 2>&1 || "$INIT_SCRIPT" start >/dev/null 2>&1 || true
				else
					"$INIT_SCRIPT" stop >/dev/null 2>&1 || true
				fi
				emit_merged_response "$out"
				;;
			pair)
				label=$(strip_q "$(jct "$REQ_FILE" get label 2>/dev/null)")
				stream=$(strip_q "$(jct "$REQ_FILE" get stream 2>/dev/null)")
				case "$stream" in
					sd | hd)
						umask 077
						"$DAEMON" set --conf "$CONF" --status "$STATUS" --pid "$PIDFILE" \
							--thingino-json "$THINGINO_JSON" --stream "$stream" >/dev/null 2>&1 || true
						;;
					*) stream="" ;;
				esac
				umask 077
				if [ -n "$label" ]; then
					out=$("$DAEMON" pair --conf "$CONF" --status "$STATUS" --pid "$PIDFILE" \
						--thingino-json "$THINGINO_JSON" --label "$label" 2>/dev/null)
				else
					out=$("$DAEMON" pair --conf "$CONF" --status "$STATUS" --pid "$PIDFILE" \
						--thingino-json "$THINGINO_JSON" 2>/dev/null)
				fi
				rc=$?
				if [ "$rc" -ne 0 ]; then
					[ -n "$out" ] && send_json "$out" "502 Bad Gateway"
					json_error 502 "Pairing with fuss-cam.us failed" "502 Bad Gateway"
				fi
				sync_thingino_json "true" "$label" "$stream"
				"$INIT_SCRIPT" reload >/dev/null 2>&1 || "$INIT_SCRIPT" start >/dev/null 2>&1 || true
				emit_merged_response "$out"
				;;
			unpair)
				"$INIT_SCRIPT" stop >/dev/null 2>&1 || true
				umask 077
				out=$("$DAEMON" unpair --conf "$CONF" --status "$STATUS" --pid "$PIDFILE" \
					--thingino-json "$THINGINO_JSON" 2>/dev/null) || json_error 500 "Unpair failed" "500 Internal Server Error"
				sync_thingino_json "false" "" ""
				emit_merged_response "$out"
				;;
			*)
				json_error 400 "Unsupported action"
				;;
		esac
		;;
	*)
		json_error 405 "Method not allowed" "405 Method Not Allowed"
		;;
esac
