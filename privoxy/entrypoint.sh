#!/bin/sh
set -e

# YTDLP_PROXY is "socks5://host:port"; privoxy only wants "host:port".
UPSTREAM="${YTDLP_PROXY#socks5://}"

if [ -z "$UPSTREAM" ]; then
  # No proxy configured (local development): not an error. Sleep, or `restart: unless-stopped`
  # would restart the container in a loop; the trap makes `docker stop` immediate.
  echo "[privoxy] YTDLP_PROXY n'est pas défini : rien à relayer, en veille." >&2
  trap 'exit 0' TERM INT
  while :; do
    sleep 3600 &
    wait $!
  done
fi

sed "s|__UPSTREAM__|${UPSTREAM}|" /etc/privoxy/config.template > /etc/privoxy/config

exec privoxy --no-daemon /etc/privoxy/config
