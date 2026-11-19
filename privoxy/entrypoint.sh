#!/bin/sh
set -e

# YTDLP_PROXY est de la forme "socks5://host:port" ; privoxy attend juste "host:port"
UPSTREAM="${YTDLP_PROXY#socks5://}"

if [ -z "$UPSTREAM" ]; then
  # Pas de proxy configuré (ex. dev local) : rien à relayer, mais ce n'est pas
  # une erreur. On reste en veille (sinon `restart: unless-stopped` relance le
  # conteneur en boucle) ; le trap permet un arrêt immédiat sur docker stop.
  echo "[privoxy] YTDLP_PROXY n'est pas défini : rien à relayer, en veille." >&2
  trap 'exit 0' TERM INT
  while :; do
    sleep 3600 &
    wait $!
  done
fi

sed "s|__UPSTREAM__|${UPSTREAM}|" /etc/privoxy/config.template > /etc/privoxy/config

exec privoxy --no-daemon /etc/privoxy/config
