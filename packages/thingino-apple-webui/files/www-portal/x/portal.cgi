#!/bin/sh
# SPDX-License-Identifier: MIT
# Captive Portal uhttpd -E handler:
# - Allowlists only first-boot setup endpoints (/api/setup, /api/setup/info, /api/wifi/scan).
# - Blocks all other /api/* routes with 403 Forbidden.
# - Redirects OS captive-portal probes (/generate_204, /hotspot-detect.html, /ncsi.txt, etc.) to /index.html.

URI="${REQUEST_URI:-/}"
PATH_ONLY="${URI%%\?*}"

case "$PATH_ONLY" in
	/api/setup | /api/setup/info | /api/wifi/scan)
		exec "${WYZE_API_CGI_BIN:-/var/www/x/api.cgi}"
		;;
	/api | /api/*)
		printf 'Status: 403 Forbidden\r\n'
		printf 'Content-Type: application/json; charset=utf-8\r\n'
		printf 'Cache-Control: no-store\r\n'
		printf 'Connection: close\r\n\r\n'
		printf '{"ok":false,"error":"portal_route_blocked"}\n'
		exit 0
		;;
esac

printf 'Status: 302 Found\r\n'
printf 'Location: http://172.16.0.1/index.html\r\n'
printf 'Cache-Control: no-store\r\n'
printf 'Content-Type: text/html; charset=UTF-8\r\n'
printf '\r\n'
printf '<!doctype html><html><head><meta http-equiv="refresh" content="0; url=http://172.16.0.1/index.html"></head><body><a href="http://172.16.0.1/index.html">Wyze Bulb Cam Setup</a></body></html>\n'
