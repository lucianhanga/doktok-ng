#!/usr/bin/env bash
# Generate a local root CA + iOS-compatible TLS server certificate for DokTok LAN HTTPS (#1111).
#
# Why a root CA instead of a single bare self-signed leaf:
#   - iPhone Chrome cannot skip a self-signed warning into a secure context; a trusted root CA gives
#     clean HTTPS with window.isSecureContext == true once installed & fully trusted on the device.
#   - Leaf certs follow Apple's rules (<=825 days -> we use 397, RSA>=2048, SAN, EKU serverAuth,
#     CA:FALSE) so iOS Chrome/Safari accept them after trusting the root CA.
#
# Private keys NEVER leave the target directory and are never committed to git.
# Root CA is reused on re-runs (so devices already trusting it stay trusted); only missing or
# --renew-leaf leaf certificates are re-issued.
#
# Usage:
#   deploy/generate-selfsigned-certs.sh [--dir DIR] [--ip EXTRA_IP]... [--dns EXTRA_DNS]...
#                                       [--new-ca] [--renew-leaf]
#
# Default dir: ${DOKTOK_TLS_CERT_DIR:-/home/lh/doktok-certs}

set -euo pipefail

CERT_DIR="${DOKTOK_TLS_CERT_DIR:-/home/lh/doktok-certs}"
NEW_CA=0
RENEW_LEAF=0
EXTRA_IPS=()
EXTRA_DNS=()

usage() {
    sed -n '2,25p' "$0"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dir)
            [[ $# -ge 2 ]] || { echo "--dir needs a value" >&2; exit 2; }
            CERT_DIR="$2"
            shift 2
            ;;
        --ip)
            [[ $# -ge 2 ]] || { echo "--ip needs a value" >&2; exit 2; }
            EXTRA_IPS+=("$2")
            shift 2
            ;;
        --dns)
            [[ $# -ge 2 ]] || { echo "--dns needs a value" >&2; exit 2; }
            EXTRA_DNS+=("$2")
            shift 2
            ;;
        --new-ca)
            NEW_CA=1
            shift
            ;;
        --renew-leaf)
            RENEW_LEAF=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

command -v openssl >/dev/null 2>&1 || { echo "openssl is required" >&2; exit 1; }

mkdir -p "$CERT_DIR"
chmod 700 "$CERT_DIR" 2>/dev/null || true

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

ROOT_KEY="$CERT_DIR/rootCA.key"
ROOT_CRT="$CERT_DIR/rootCA.crt"
SERVER_KEY="$CERT_DIR/server.key"
SERVER_CRT="$CERT_DIR/server.crt"

if [[ "$NEW_CA" -eq 1 || ! -f "$ROOT_KEY" || ! -f "$ROOT_CRT" ]]; then
    echo "Generating new root CA in $CERT_DIR ..."
    cat > "$TMP_DIR/ca.cnf" <<'EOF'
[ req ]
default_bits = 3072
prompt = no
distinguished_name = dn
x509_extensions = v3_ca

[ dn ]
CN = DokTok NG Local Root CA
O = DokTok Local

[ v3_ca ]
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
EOF
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$TMP_DIR/rootCA.key" 2>/dev/null
    openssl req -new -x509 -key "$TMP_DIR/rootCA.key" -out "$TMP_DIR/rootCA.crt" -days 3650 -sha256 -config "$TMP_DIR/ca.cnf"
    mv "$TMP_DIR/rootCA.key" "$ROOT_KEY"
    mv "$TMP_DIR/rootCA.crt" "$ROOT_CRT"
else
    echo "Reusing existing root CA: $ROOT_CRT"
fi

if [[ "$RENEW_LEAF" -eq 1 || ! -f "$SERVER_KEY" || ! -f "$SERVER_CRT" ]]; then
    echo "Issuing server leaf certificate (397 days, iOS rules) ..."
    # Build SAN list: loopback, LAN IPv4s from interfaces (skip 172.x docker bridges), DNS names.
    declare -a SAN_IPS=("127.0.0.1")
    if command -v hostname >/dev/null 2>&1; then
        for ip in $(hostname -I 2>/dev/null || true); do
            if [[ "$ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ && ! "$ip" =~ ^172\. && ! "$ip" =~ ^127\. ]]; then
                SAN_IPS+=("$ip")
            fi
        done
    fi
    for ip in "${EXTRA_IPS[@]:-}"; do
        [[ -n "$ip" ]] && SAN_IPS+=("$ip")
    done
    # Deduplicate IPs preserving order.
    declare -a UNIQ_IPS=()
    for ip in "${SAN_IPS[@]}"; do
        found=0
        for u in ${UNIQ_IPS[@]+"${UNIQ_IPS[@]}"}; do
            [[ "$u" == "$ip" ]] && found=1
        done
        [[ "$found" -eq 0 ]] && UNIQ_IPS+=("$ip")
    done

    declare -a SAN_DNS=("localhost" "cmp-02" "cmp-02.local")
    for d in "${EXTRA_DNS[@]:-}"; do
        [[ -n "$d" ]] && SAN_DNS+=("$d")
    done

    {
        echo "[ alt_names ]"
        i=1
        for d in "${SAN_DNS[@]}"; do
            echo "DNS.$i = $d"
            i=$((i + 1))
        done
        i=1
        for ip in "${UNIQ_IPS[@]}"; do
            echo "IP.$i = $ip"
            i=$((i + 1))
        done
    } > "$TMP_DIR/san.cnf"

    cat > "$TMP_DIR/leaf_ext.cnf" <<'EOF'
[ v3_server ]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always,issuer
subjectAltName = @alt_names

EOF
    cat "$TMP_DIR/san.cnf" >> "$TMP_DIR/leaf_ext.cnf"

    cat > "$TMP_DIR/req.cnf" <<'EOF'
[ req ]
default_bits = 2048
prompt = no
distinguished_name = dn

[ dn ]
CN = DokTok LAN Server
O = DokTok Local
EOF

    SERIAL="0x$(openssl rand -hex 16)"
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$TMP_DIR/server.key" 2>/dev/null
    openssl req -new -key "$TMP_DIR/server.key" -out "$TMP_DIR/server.csr" -config "$TMP_DIR/req.cnf"
    openssl x509 -req -in "$TMP_DIR/server.csr" -CA "$ROOT_CRT" -CAkey "$ROOT_KEY" \
        -set_serial "$SERIAL" -days 397 -sha256 \
        -extfile "$TMP_DIR/leaf_ext.cnf" -extensions v3_server -out "$TMP_DIR/server.crt"

    mv "$TMP_DIR/server.key" "$SERVER_KEY"
    mv "$TMP_DIR/server.crt" "$SERVER_CRT"
else
    echo "Server leaf exists; use --renew-leaf to re-issue with the same root CA."
fi

chmod 600 "$ROOT_KEY" "$SERVER_KEY"
chmod 644 "$ROOT_CRT" "$SERVER_CRT"

openssl verify -CAfile "$ROOT_CRT" "$SERVER_CRT"
echo ""
echo "Certificates ready in $CERT_DIR:"
echo "  Public root CA to install on devices: $ROOT_CRT"
echo "  Server certificate + key:             $SERVER_CRT / $SERVER_KEY"
echo "Leaf validity:"
openssl x509 -in "$SERVER_CRT" -noout -dates -ext subjectAltName
CA_FP="$(openssl x509 -in "$ROOT_CRT" -noout -fingerprint -sha256 | sed 's/.*=//')"
{
    printf 'Root CA SHA-256 fingerprint (colon-separated, compare BEFORE trusting on phone):\n'
    printf '  %s\n' "$CA_FP"
    printf 'Out-of-band verification on the server (SSH / console - NOT over HTTP):\n'
    printf '  openssl x509 -in %s -noout -fingerprint -sha256\n' "$ROOT_CRT"
} | tee "$CERT_DIR/rootCA.fingerprint.txt"
chmod 0644 "$CERT_DIR/rootCA.fingerprint.txt"
echo "WARNING: downloading rootCA.crt over plain HTTP alone is NOT proof of authenticity -"
echo "compare this SHA-256 fingerprint out-of-band on the phone install screen BEFORE trusting it."
