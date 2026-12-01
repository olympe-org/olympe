"""Serves a video file with Range support (progressive playback in <video>, resumable downloads),
shared by downloads and the Library."""
import os
import re
import unicodedata
import urllib.parse

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse

RANGE_CHUNK_BYTES = 1024 * 1024
VIDEO_MEDIA_TYPE = "video/mp4"
AUDIO_MEDIA_TYPE = "audio/mpeg"
_RANGE_RE = re.compile(r"bytes=(\d+)-(\d*)")


def _iter_file_range(path: str, start: int, end: int, chunk_size: int = RANGE_CHUNK_BYTES):
  with open(path, "rb") as f:
    f.seek(start)
    remaining = end - start + 1
    while remaining > 0:
      chunk = f.read(min(chunk_size, remaining))
      if not chunk:
        break
      remaining -= len(chunk)
      yield chunk


def serve_video(request: Request, path: str, filename: str, inline: bool, title: str):
  """`inline`: played in the browser, else forced download. `title` is sent URL-encoded in X-Job-Title."""
  # HTTP headers are latin-1: the file name is folded to ASCII and the full title goes in X-Job-Title.
  media_type = AUDIO_MEDIA_TYPE if path.endswith(".mp3") else VIDEO_MEDIA_TYPE
  extension = os.path.splitext(path)[1] or ".mp4"
  filename = os.path.splitext(filename)[0] + extension
  filename = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode()
  filename = re.sub(r'[\x00-\x1f\x7f"\\]', "", filename) or "video.mp4"      # a title never shapes the header
  disposition = f"{'inline' if inline else 'attachment'}; filename=\"{filename}\""
  headers = {"Content-Disposition": disposition, "Accept-Ranges": "bytes", "X-Job-Title": urllib.parse.quote(title)}
  file_size = os.path.getsize(path)
  range_header = request.headers.get("range")
  if not range_header:
    return FileResponse(path, media_type=media_type, filename=filename, headers=headers)
  match = _RANGE_RE.match(range_header)
  if not match:
    raise HTTPException(status_code=416, detail="Range invalide.")
  start = int(match.group(1))
  end = min(int(match.group(2)) if match.group(2) else file_size - 1, file_size - 1)
  if start > end or start >= file_size:
    raise HTTPException(status_code=416, detail="Range invalide.")
  return StreamingResponse(
    _iter_file_range(path, start, end), status_code=206, media_type=media_type,
    headers={**headers, "Content-Range": f"bytes {start}-{end}/{file_size}", "Content-Length": str(end - start + 1)},
  )
