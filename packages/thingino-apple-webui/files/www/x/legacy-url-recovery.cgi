#!/bin/sh
# SPDX-License-Identifier: MIT
# uhttpd -E router: dispatches /api/* to /var/www/x/api.cgi, /docs -> docs.html,
# /setup -> setup.html, /ca.crt -> uhttpd TLS cert, and falls back to / SPA.

set -u

METHOD="${REQUEST_METHOD:-GET}"
URI="${REQUEST_URI:-/}"
PATH_ONLY="${URI%%\?*}"
AUTH_CONF="/etc/wyze-bulb-auth.conf"
ADOPT_CONF="/etc/wyze-adopt.conf"

check_managed_ip() {
	[ -f "$ADOPT_CONF" ] && grep -q '^managed=1$' "$ADOPT_CONF" 2>/dev/null || return 0
	_mip=$(awk -F= '$1=="nvr_ip"{sub(/^[^=]*=/,"");print;exit}' "$ADOPT_CONF" 2>/dev/null | tr -d '\r\n')
	_peer="${REMOTE_ADDR:-}"
	case "$_peer" in
		::ffff:*|::FFFF:*) _peer="${_peer#*:ffff:}"; _peer="${_peer#*:FFFF:}" ;;
	esac
	if [ "$_peer" = "127.0.0.1" ] || [ "$_peer" = "::1" ]; then
		return 0
	fi
	if [ -n "$_mip" ] && [ "$_peer" = "$_mip" ]; then
		return 0
	fi
	printf "Status: 403 Forbidden\r\nContent-Type: text/plain\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\nManaged by NVR\n"
	exit 0
}

check_docs_auth() {
	check_managed_ip
	[ -f "$AUTH_CONF" ] && grep -q '^auth_enabled=1$' "$AUTH_CONF" 2>/dev/null || return 0
	_hdr="${HTTP_AUTHORIZATION:-}"
	_b64=""
	case "$_hdr" in
		*" "*)
			_scheme=$(printf '%s' "${_hdr%% *}" | tr 'A-Z' 'a-z')
			[ "$_scheme" = "basic" ] && _b64="${_hdr#* }"
			;;
	esac
	if [ -n "$_b64" ]; then
		_dec=$(printf '%s' "$_b64" | base64 -d 2>/dev/null || true)
		case "$_dec" in
			*:*)
				_u="${_dec%%:*}"; _p="${_dec#*:}"
				_wu=$(awk -F= '$1=="admin_user"{sub(/^[^=]*=/,"");print;exit}' "$AUTH_CONF")
				_st=$(awk -F= '$1=="admin_salt"{sub(/^[^=]*=/,"");print;exit}' "$AUTH_CONF")
				_wh=$(awk -F= '$1=="admin_sha256"{sub(/^[^=]*=/,"");print;exit}' "$AUTH_CONF")
				if [ -n "$_st" ] && [ -n "$_wh" ] && [ "$_u" = "$_wu" ]; then
					_gh=$(printf '%s:%s' "$_st" "$_p" | sha256sum 2>/dev/null | awk '{print $1}')
					if [ "$_gh" = "$_wh" ]; then
						return 0
					fi
				fi
				;;
		esac
	fi
	printf "Status: 401 Unauthorized\r\nWWW-Authenticate: Basic realm=\"Protected Area\"\r\nContent-Type: text/plain\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\nAuthorization Required\n"
	exit 0
}

case "$PATH_ONLY" in
	/api | /api/*)
		exec /var/www/x/api.cgi
		;;
	/snapshot.jpg | /snap.jpg)
		_qs="${QUERY_STRING:-}"
		[ -z "$_qs" ] && [ "$URI" != "$PATH_ONLY" ] && _qs="${URI#*\?}"
		REQUEST_URI="/api/snapshot.jpg${_qs:+?$_qs}"
		export REQUEST_URI
		exec /var/www/x/api.cgi
		;;
	/docs | /docs/)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || { printf "Status: 405 Method Not Allowed\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\nMethod Not Allowed\n"; exit 0; }
		check_docs_auth
		printf "Status: 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n"
		cat /var/www/docs.html
		exit 0
		;;
	/setup | /setup/)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || { printf "Status: 405 Method Not Allowed\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\nMethod Not Allowed\n"; exit 0; }
		check_managed_ip
		if [ ! -f /run/portal_mode ] || { [ -f "$AUTH_CONF" ] && grep -q '^auth_enabled=1$' "$AUTH_CONF" 2>/dev/null; }; then
			check_docs_auth
		fi
		printf "Status: 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n"
		cat /var/www/setup.html
		exit 0
		;;
	/ca.crt)
		[ "$METHOD" = "GET" ] || [ "$METHOD" = "HEAD" ] || { printf "Status: 405 Method Not Allowed\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\nMethod Not Allowed\n"; exit 0; }
		if [ -s /etc/ssl/certs/uhttpd.crt ]; then
			printf "Status: 200 OK\r\nContent-Type: application/x-x509-ca-cert\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n"
			cat /etc/ssl/certs/uhttpd.crt
			exit 0
		fi
		printf "Status: 404 Not Found\r\nContent-Type: text/plain\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\nCertificate not generated yet\n"
		exit 0
		;;
esac

printf "Status: 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\n"
printf '%s\n' '<!doctype html><html><head><meta charset="utf-8"><title>Redirecting</title><noscript><meta http-equiv="refresh" content="0; url=/"></noscript></head><body><script>(function(){var m=location.pathname.match(/^(\/proxy\/[^\/]+)(\/|$)/);window.location.replace(m?m[1]+"/":"/");})();</script></body></html>'
