FROM debian:bookworm-slim

# HTTP -> SOCKS5 bridge: ffmpeg cannot speak SOCKS5 and must go through the same residential
# proxy (Raspberry Pi) as yt-dlp.
RUN apt-get update && apt-get install -y --no-install-recommends privoxy \
  && rm -rf /var/lib/apt/lists/*

COPY config.template /etc/privoxy/config.template
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8118

CMD ["/entrypoint.sh"]
