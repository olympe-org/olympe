"""Service d'un fichier vidéo avec prise en charge des requêtes Range
(lecture progressive dans une balise <video>, reprise de téléchargement) —
partagé par les jobs de téléchargement et « Mes vidéos »."""
import os
import re
import unicodedata
import urllib.parse

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse

RANGE_CHUNK_BYTES = 1024 * 1024
VIDEO_MEDIA_TYPE = "video/mp4"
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
  """`inline` : lecture dans le navigateur ; sinon téléchargement forcé.
  `title` est renvoyé encodé URL dans X-Job-Title (decodeURIComponent côté front)."""
  # En-tête HTTP = latin-1 : un titre accentué (« vidéo ») le rendrait illisible
  # ou invalide selon le client. Nom replié en ASCII, titre complet dans X-Job-Title.
  filename = unicodedata.normalize("NFKD", filename).encode("ascii", "ignore").decode() or "video.mp4"
  disposition = f"{'inline' if inline else 'attachment'}; filename=\"{filename}\""
  headers = {"Content-Disposition": disposition, "Accept-Ranges": "bytes", "X-Job-Title": urllib.parse.quote(title)}
  file_size = os.path.getsize(path)
  range_header = request.headers.get("range")
  if not range_header:
    return FileResponse(path, media_type=VIDEO_MEDIA_TYPE, filename=filename, headers=headers)
  match = _RANGE_RE.match(range_header)
  if not match:
    raise HTTPException(status_code=416, detail="Range invalide.")
  start = int(match.group(1))
  end = min(int(match.group(2)) if match.group(2) else file_size - 1, file_size - 1)
  if start > end or start >= file_size:
    raise HTTPException(status_code=416, detail="Range invalide.")
  return StreamingResponse(
    _iter_file_range(path, start, end), status_code=206, media_type=VIDEO_MEDIA_TYPE,
    headers={**headers, "Content-Range": f"bytes {start}-{end}/{file_size}", "Content-Length": str(end - start + 1)},
  )
