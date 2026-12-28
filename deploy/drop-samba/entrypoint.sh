#!/usr/bin/env bash
set -euo pipefail

GUEST_MODE="$(printf '%s' "${DOKTOK_DROP_GUEST:-true}" | tr '[:upper:]' '[:lower:]')"
case "$GUEST_MODE" in
    true|yes|1) GUEST_MODE="true" ;;
    false|no|0) GUEST_MODE="false" ;;
    *)
        echo "error: DOKTOK_DROP_GUEST must be true or false (got ${GUEST_MODE@Q})" >&2
        exit 1
        ;;
esac

groupadd --gid 20001 doktokdrop 2>/dev/null || true
useradd --uid 20001 --gid 20001 --no-create-home --shell /usr/sbin/nologin doktokdrop 2>/dev/null || true

mkdir -p /drop /drop/enhanced /drop/_rejected /var/log/samba /run/samba /var/lib/samba/private
chown 20001:20001 /drop /drop/enhanced /drop/_rejected
chmod 0775 /drop /drop/enhanced /drop/_rejected

if [ "$GUEST_MODE" = "true" ]; then
    GUEST_LINE="    guest ok = yes"
    VALID_USERS_LINE=""
else
    SMB_USER="${DOKTOK_DROP_SMB_USER:-}"
    SMB_PASSWORD="${DOKTOK_DROP_SMB_PASSWORD:-}"
    if [[ ! "$SMB_USER" =~ ^[a-zA-Z0-9._-]{1,32}$ ]]; then
        echo "error: DOKTOK_DROP_SMB_USER must match ^[a-zA-Z0-9._-]{1,32}$" >&2
        exit 1
    fi
    if [ -z "$SMB_PASSWORD" ] || [ "${#SMB_PASSWORD}" -gt 128 ]; then
        echo "error: DOKTOK_DROP_SMB_PASSWORD must be 1..128 characters" >&2
        exit 1
    fi
    if [[ "$SMB_PASSWORD" == *$'\n'* || "$SMB_PASSWORD" == *$'\r'* ]]; then
        echo "error: DOKTOK_DROP_SMB_PASSWORD must not contain newlines" >&2
        exit 1
    fi
    if ! id "$SMB_USER" >/dev/null 2>&1; then
        useradd -M -s /usr/sbin/nologin -- "$SMB_USER"
    fi
    printf '%s\n%s\n' "$SMB_PASSWORD" "$SMB_PASSWORD" | smbpasswd -a -s -- "$SMB_USER"
    GUEST_LINE="    guest ok = no"
    VALID_USERS_LINE="    valid users = ${SMB_USER}"
fi

cat > /etc/samba/smb.conf <<EOF
[global]
    server role = standalone server
    security = user
    passdb backend = tdbsam
    map to guest = Bad User
    guest account = nobody
    server min protocol = SMB2_10
    ntlm auth = ntlmv2-only
    load printers = no
    printing = bsd
    disable spoolss = yes
    log file = /dev/stdout
    max log size = 200
    private dir = /var/lib/samba/private
    hosts allow = 192.168.0.0/16 10.0.0.0/8 172.16.0.0/12 127.0.0.1
    hosts deny = 0.0.0.0/0

[doktok-drop]
    path = /drop
    browseable = yes
    read only = no
    force user = doktokdrop
    force group = doktokdrop
    create mask = 0664
    directory mask = 0775
    hide dot files = yes
    veto files = /.*/~\$*/*.part/*.tmp/
    delete veto files = no
${GUEST_LINE}
${VALID_USERS_LINE}
EOF

testparm -s >/dev/null

if [ "${1:-}" = "test-config" ]; then
    testparm -s
    exit 0
fi
if [ "$#" -gt 0 ]; then
    exec "$@"
fi

exec smbd -F --no-process-group
