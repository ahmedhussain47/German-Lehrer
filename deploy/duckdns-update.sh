#!/usr/bin/env bash
# Points your DuckDNS name at this VM's public IP. Run by deutsch-lehrer-duckdns.timer.
# Reads /etc/deutsch-lehrer/duckdns.conf (root-only, chmod 600):
#   DUCKDNS_DOMAIN=lernwerk        # the part before .duckdns.org
#   DUCKDNS_TOKEN=...              # from duckdns.org, never commit it
# The token is passed to curl through stdin, so it never shows up in the
# process list or in the journal.
set -euo pipefail

CONF=/etc/deutsch-lehrer/duckdns.conf
if [[ ! -r "$CONF" ]]; then
  echo "duckdns: $CONF missing" >&2
  exit 1
fi
# shellcheck disable=SC1090
source "$CONF"
: "${DUCKDNS_DOMAIN:?DUCKDNS_DOMAIN not set}"
: "${DUCKDNS_TOKEN:?DUCKDNS_TOKEN not set}"

# Empty ip= lets DuckDNS use the address the request comes from.
result=$(printf 'url = "https://www.duckdns.org/update?domains=%s&token=%s&ip="\n' \
  "$DUCKDNS_DOMAIN" "$DUCKDNS_TOKEN" | curl -fsS --max-time 20 -K -)

if [[ "$result" == OK* ]]; then
  echo "duckdns: ${DUCKDNS_DOMAIN}.duckdns.org updated"
else
  echo "duckdns: update failed (DuckDNS answered: ${result:0:2})" >&2
  exit 1
fi
