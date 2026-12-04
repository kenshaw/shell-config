#!/bin/bash

# certbot deploy hook: copy the cast.sh certificate into the user's home
#
# install (as root-owned copy, since root runs it):
#
#   sudo install -m 0755 -o root -g root \
#     ~/src/shell-config/sway/cast-cert-hook.sh \
#     /etc/letsencrypt/renewal-hooks/deploy/cast-cert.sh
#
# certbot runs every script in renewal-hooks/deploy/ after each successful
# issuance or renewal, with RENEWED_LINEAGE set to the certificate's live
# directory. other certificates are ignored.
#
# files end up in ~/.config/cast/tls, readable only by the user:
#   fullchain.pem  0600
#   privkey.pem    0600

set -eu

CAST_USER=ken
CAST_DOMAIN=cast.xoxo.sh
FQDN=$(hostname).$CAST_DOMAIN

if [[ "${RENEWED_LINEAGE:-}" != "/etc/letsencrypt/live/$FQDN" ]]; then
  exit 0
fi

HOME_DIR=$(getent passwd "$CAST_USER" | cut -d: -f6)
BASE=$HOME_DIR/.config/cast
DEST=$BASE/tls

# create each level explicitly: install -d would leave intermediate
# directories owned by root
install -d -m 0700 -o "$CAST_USER" -g "$CAST_USER" "$BASE"
install -d -m 0700 -o "$CAST_USER" -g "$CAST_USER" "$DEST"

# mode and owner are applied at creation, so the private key is never
# world-readable, not even briefly
install -m 0600 -o "$CAST_USER" -g "$CAST_USER" "$RENEWED_LINEAGE/fullchain.pem" "$DEST/fullchain.pem"
install -m 0600 -o "$CAST_USER" -g "$CAST_USER" "$RENEWED_LINEAGE/privkey.pem" "$DEST/privkey.pem"
