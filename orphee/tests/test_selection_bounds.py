"""The bounds the AI originally proposed, exposed next to the adjusted ones (`original_segments`, `modified`)
for the "AI proposal" button. Pure, no database."""
from app.projects.views import original_segments, selection_view


class _Signer:
  def moment_thumbnail(self, moment_id):
    return f"/clipper/moments/{moment_id}/thumbnail?token=t"


def _row(kind="moment", segments=None, moment_segments=None, **extra):
  return {"id": "s1", "project_source_id": "p1", "kind": kind, "moment_id": "m1" if kind == "moment" else None, "position": 0,
          "label": None, "segments": segments or [{"start": 100, "end": 140}], "scene": None, "created_at": None, "updated_at": None,
          "moment_segments": moment_segments, **extra}


AI = [{"start": 100.0, "end": 140.0, "start_visual": "vu début", "end_visual": "vu fin"}]


def test_the_original_bounds_come_without_the_internal_descriptions():
  assert original_segments(_row(moment_segments=AI)) == [{"start": 100.0, "end": 140.0}]


def test_a_manual_range_has_no_ai_proposal():
  view = selection_view(_row(kind="range", moment_segments=None), _Signer())
  assert view["original_segments"] is None and view["modified"] is False


def test_untouched_bounds_are_not_flagged_as_modified():
  view = selection_view(_row(segments=[{"start": 100, "end": 140}], moment_segments=AI), _Signer())
  assert view["original_segments"] == [{"start": 100.0, "end": 140.0}] and view["modified"] is False


def test_adjusted_bounds_keep_the_original_next_to_them():
  view = selection_view(_row(segments=[{"start": 95, "end": 150}], moment_segments=AI), _Signer())
  assert view["segments"] == [{"start": 95, "end": 150}] and view["modified"] is True
  assert view["original_segments"] == [{"start": 100.0, "end": 140.0}]


def test_a_compilation_proposal_keeps_every_segment():
  two = AI + [{"start": 300.0, "end": 330.0, "start_visual": "a", "end_visual": "b"}]
  assert original_segments(_row(moment_segments=two)) == [{"start": 100.0, "end": 140.0}, {"start": 300.0, "end": 330.0}]


def test_a_moment_that_disappeared_has_no_proposal_but_the_selection_survives():
  view = selection_view(_row(moment_segments=None), _Signer())
  assert view["original_segments"] is None and view["modified"] is False
