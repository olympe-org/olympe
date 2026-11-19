"""Store montage en mémoire (remplace app.montage_store dans les tests) —
aucune base réelle n'est touchée."""
import uuid
from datetime import datetime, timezone

from app import montage_store


class FakeMontageStore:
  def __init__(self):
    self.scenes, self.batches, self.renders, self.presets, self.crops = {}, {}, {}, {}, []

  @staticmethod
  def _now():
    return datetime.now(timezone.utc)

  async def create_scene(self, user_id, scene, lineage_id=None):
    lineage = lineage_id or str(uuid.uuid4())
    version = 1 + max((s["version"] for s in self.scenes.values() if s["lineage_id"] == lineage), default=0)
    row = {"id": str(uuid.uuid4()), "user_id": user_id, "lineage_id": lineage, "version": version, "scene": scene,
           "created_at": self._now()}
    self.scenes[row["id"]] = row
    return row

  async def get_scene(self, scene_id):
    return self.scenes.get(scene_id)

  async def list_scene_versions(self, lineage_id):
    return sorted((s for s in self.scenes.values() if s["lineage_id"] == lineage_id), key=lambda s: s["version"])

  async def create_batch(self, user_id, source_id, title):
    row = {"id": str(uuid.uuid4()), "user_id": user_id, "source_id": source_id, "title": title,
           "email_sent_at": None, "created_at": self._now()}
    self.batches[row["id"]] = row
    return row

  async def get_batch(self, batch_id):
    return self.batches.get(batch_id)

  async def claim_batch_email(self, batch_id):
    if self.batches[batch_id]["email_sent_at"] is not None:
      return False
    self.batches[batch_id]["email_sent_at"] = self._now()
    return True

  async def create_render(self, user_id, batch_id, scene_id, moment_id, language, previous_render_id=None):
    row = {"id": str(uuid.uuid4()), "user_id": user_id, "batch_id": batch_id, "scene_id": scene_id,
           "moment_id": moment_id, "previous_render_id": previous_render_id, "language": language,
           "status": "queued", "progress": None, "message": "En file d'attente.", "error": None, "error_code": None,
           "error_action": None, "warnings": [], "hashtags": [], "credits": [], "created_at": self._now(),
           "updated_at": self._now(), "finished_at": None}
    self.renders[row["id"]] = row
    return row

  async def get_render(self, render_id):
    return self.renders.get(render_id)

  async def list_batch_renders(self, batch_id):
    return [r for r in self.renders.values() if r["batch_id"] == batch_id]

  async def update_render(self, render_id, **fields):
    unknown = set(fields) - montage_store._UPDATABLE_COLUMNS
    assert not unknown, unknown
    self.renders[render_id].update(fields, updated_at=self._now())

  async def list_videos(self, user_id, limit, offset):
    rows = [r for r in self.renders.values() if r["status"] == "done" and (user_id is None or r["user_id"] == user_id)]
    return rows[offset: offset + limit]

  async def count_videos(self, user_id):
    return len(await self.list_videos(user_id, 10_000, 0))

  async def create_user_preset(self, user_id, name, description, template):
    row = {"id": str(uuid.uuid4()), "user_id": user_id, "name": name, "description": description,
           "template": template, "created_at": self._now()}
    self.presets[row["id"]] = row
    return row

  async def list_user_presets(self, user_id):
    return [p for p in self.presets.values() if p["user_id"] == user_id]

  async def get_user_preset(self, preset_id):
    return self.presets.get(preset_id)

  async def add_channel_crops(self, user_id, platform, channel_id, slots):
    for slot in slots:
      self.crops.append({"user_id": user_id, "platform": platform, "channel_id": channel_id, **slot})

  async def latest_channel_crops(self, user_id, platform, channel_id):
    latest = {}
    for crop in self.crops:
      if (crop["user_id"], crop["platform"], crop["channel_id"]) == (user_id, platform, channel_id):
        latest[crop["slot_index"]] = crop
    return [latest[i] for i in sorted(latest)]


def install(monkeypatch) -> FakeMontageStore:
  fake = FakeMontageStore()
  for name in ("create_scene", "get_scene", "list_scene_versions", "create_batch", "get_batch", "claim_batch_email",
               "create_render", "get_render", "list_batch_renders", "update_render", "list_videos", "count_videos",
               "create_user_preset", "list_user_presets", "get_user_preset", "add_channel_crops", "latest_channel_crops"):
    monkeypatch.setattr(montage_store, name, getattr(fake, name))
  return fake
