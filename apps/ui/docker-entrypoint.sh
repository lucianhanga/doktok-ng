#!/bin/sh
set -eu

BASE_CADDYFILE="/etc/caddy/Caddyfile"
RUNTIME_CADDYFILE="/tmp/caddy-runtime/Caddyfile"

mkdir -p "$(dirname "$RUNTIME_CADDYFILE")"
cp "$BASE_CADDYFILE" "$RUNTIME_CADDYFILE"

cert_file="${DOKTOK_TLS_CERT_FILE:-/etc/caddy/certs/server.crt}"
key_file="${DOKTOK_TLS_KEY_FILE:-/etc/caddy/certs/server.key}"

addr="${DOKTOK_SITE_ADDRESS:-:80}"
host="${addr#http://}"
host="${host#https://}"
host="${host%%/*}"
case "$host" in
	""|:*|\[*\]|localhost|localhost:*)
		is_domain=0
		;;
	*)
		bare="${host%%:*}"
		case "$bare" in
			*[!0-9.]*) is_domain=1 ;;
			*) is_domain=0 ;;
		esac
		;;
esac

if [ "$is_domain" -eq 1 ]; then
	echo "DOKTOK_SITE_ADDRESS=$addr: domain site address — Caddy automatic HTTPS enabled (no static self-signed https://:443 block)" >&2
elif [ -s "$cert_file" ] && [ -s "$key_file" ]; then
	cat >> "$RUNTIME_CADDYFILE" <<'EOF'

https://:443 {
	tls {$DOKTOK_TLS_CERT_FILE:/etc/caddy/certs/server.crt} {$DOKTOK_TLS_KEY_FILE:/etc/caddy/certs/server.key}
	import doktok_edge
}
EOF
else
	echo "WARN: TLS cert/key not found in /etc/caddy/certs — serving HTTP only (run deploy/generate-selfsigned-certs.sh to enable HTTPS)" >&2
fi

exec /usr/bin/caddy "$@"
