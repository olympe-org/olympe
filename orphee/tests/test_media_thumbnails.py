"""Signed thumbnail URLs: one signer per response (a shared expiry, no call per thumbnail), tokens tied to
the user AND the resource, returned directly in the lists (moments, history, renders, tracking)."""
from datetime import datetime, timezone

import pytest
from jose import jwt

from app import media_tokens
from app.config import JWT_SECRET
from app.routers import clipper as clipper_router
from app.montage.views import render_view, video_view

USER = {"id": "u1", "token_version": 3, "is_admin": False}


def _claims(url):
  return jwt.decode(url.split("token=")[1], JWT_SECRET, algorithms=["HS256"])


def test_one_signer_gives_every_thumbnail_of_a_response_the_same_expiry():
  signer = media_tokens.MediaSigner.create(USER, 6)
  first, second = signer.moment_thumbnail("m1"), signer.render_thumbnail("r1")
  assert first.startswith("/clipper/moments/m1/thumbnail?token=") and second.startswith("/montage/videos/r1/thumbnail?token=")
  a, b = _claims(first), _claims(second)
  assert a["exp"] == b["exp"] == int(signer.expires_at.timestamp())
  assert (a["sub"], a["kind"], a["res"], a["tv"], a["type"]) == ("u1", "moment_thumbnail", "m1", 3, "media")
  assert (b["kind"], b["res"]) == ("render_thumbnail", "r1")
  assert 5.9 < (signer.expires_at - datetime.now(timezone.utc)).total_seconds() / 3600 <= 6


def test_a_thumbnail_token_is_bound_to_its_user_and_resource_and_only_reads():
  signer = media_tokens.MediaSigner.create(USER, 1)
  token = signer.moment_thumbnail("m1").split("token=")[1]
  assert media_tokens.verify_media_token(token, media_tokens.KIND_MOMENT_THUMBNAIL, "m1") is not None
  assert media_tokens.verify_media_token(token, media_tokens.KIND_MOMENT_THUMBNAIL, "m2") is None          # autre moment
  assert media_tokens.verify_media_token(token, media_tokens.KIND_RENDER_THUMBNAIL, "m1") is None          # autre usage
  assert media_tokens.verify_media_token(token, media_tokens.KIND_RENDER_FILE, "m1") is None               # does not read a video
  with pytest.raises(Exception):
    media_tokens.authorize_media_token(token, media_tokens.KIND_MOMENT_THUMBNAIL, "m1", "someone-else", USER)   # another owner


def test_moments_and_history_carry_signed_thumbnails_and_the_bare_path_without_a_signer():
  signer = media_tokens.MediaSigner.create(USER, 1)
  moment = {"id": "m1", "format": "short", "category": "funny", "display_title": "T", "publish_title": "T", "thumbnail_path": "/x.jpg",
            "segments": [{"start": 1, "end": 2}], "verify_status": "unverified", "publish_hashtags": []}
  assert clipper_router._moment_view(moment, False, signer)["thumbnail_url"].startswith("/clipper/moments/m1/thumbnail?token=")
  assert clipper_router._moment_view(moment, False)["thumbnail_url"] == "/clipper/moments/m1/thumbnail"
  assert clipper_router._moment_view({**moment, "thumbnail_path": None}, False, signer)["thumbnail_url"] is None
  row = {"id": "s1", "top_moment_id": "m9", "top_thumbnail_path": "/y.jpg", "status": "analyzed"}
  assert clipper_router._history_list_item_view(row, False, signer)["thumbnail_url"].startswith("/clipper/moments/m9/thumbnail?token=")
  assert clipper_router._history_list_item_view({**row, "top_thumbnail_path": None}, False, signer)["thumbnail_url"] is None


def test_the_video_of_a_render_view_has_a_signed_thumbnail_when_a_signer_is_given():
  render = {"id": "r1", "user_id": "u1", "batch_id": "b1", "scene_id": "s1", "status": "done", "thumbnail_path": "/t.jpg",
            "finished_at": datetime.now(timezone.utc), "file_state": "available"}
  signer = media_tokens.MediaSigner.create(USER, 1)
  assert render_view(render, False, signer=signer)["video"]["thumbnail_url"].startswith("/montage/videos/r1/thumbnail?token=")
  assert video_view(render)["thumbnail_url"] == "/montage/videos/r1/thumbnail"
  assert video_view({**render, "thumbnail_path": None}, signer=signer)["thumbnail_url"] is None
  assert video_view({**render, "pinned_at": datetime.now(timezone.utc)}, 30)["expires_at"] is None and video_view(render, 30)["expires_at"]
