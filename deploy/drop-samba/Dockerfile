# syntax=docker/dockerfile:1
# Minimal self-contained Samba server for the LAN scanner drop folder (#1189).
# Build context = deploy/drop-samba (compose build context):
#   docker build -f deploy/drop-samba/Dockerfile -t doktok-drop-samba deploy/drop-samba
FROM debian:bookworm-slim

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends samba \
    && rm -rf /var/lib/apt/lists/*

COPY entrypoint.sh /usr/local/bin/drop-samba-entrypoint.sh
RUN chmod 0755 /usr/local/bin/drop-samba-entrypoint.sh \
    && mkdir -p /var/log/samba /var/lib/samba/private /run/samba

# Runs as root so smbd can force share IO to uid/gid 20001 (doktokdrop) and switch users.
ENTRYPOINT ["/usr/local/bin/drop-samba-entrypoint.sh"]
