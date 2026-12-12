#!/bin/sh
# SPDX-License-Identifier: MIT
# uhttpd -E router: dispatches /api/* to /var/www/x/api.cgi, /docs -> docs.html,
# /setup -> setup.html, /ca.crt -> uhttpd TLS cert, and falls back to / SPA.

URI="${REQUEST_URI:-/}"
PATH_ONLY="${URI%%\?*}"

case "$PATH_ONLY" in
	/api | /api/*)
		exec /var/www/x/api.cgi
		;;
	/docs | /docs/)
		printf "Status: 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n\r\n"
		cat /var/www/docs.html
		exit 0
		;;
	/setup | /setup/)
		printf "Status: 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n\r\n"
		cat /var/www/setup.html
		exit 0
		;;
	/ca.crt)
		if [ -s /etc/ssl/certs/uhttpd.crt ]; then
			printf "Status: 200 OK\r\nContent-Type: application/x-x509-ca-cert\r\nCache-Control: no-store\r\n\r\n"
			cat /etc/ssl/certs/uhttpd.crt
			exit 0
		fi
		printf "Status: 404 Not Found\r\nContent-Type: text/plain\r\n\r\nCertificate not generated yet\n"
		exit 0
		;;
esac

printf "Status: 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n\r\n"
printf '%s\n' '<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=/"><title>Redirecting</title></head><body><script>window.location.replace("/");</script></body></html>'
