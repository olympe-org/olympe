"""Groups a render's downloads (pure function): nearby extracts of one video share ONE segment."""
from dataclasses import dataclass


@dataclass(frozen=True)
class SegmentRequest:
  clip_index: int
  url: str
  start: float
  end: float


@dataclass(frozen=True)
class Segment:
  url: str
  start: float
  end: float
  clip_indexes: tuple[int, ...]


def plan_segments(requests: list[SegmentRequest], margin: float, merge_gap: float) -> list[Segment]:
  """One segment per group of extracts of a URL whose ranges (margin included) touch or are closer
  than `merge_gap` seconds."""
  segments: list[Segment] = []
  by_url: dict[str, list[SegmentRequest]] = {}
  for request in requests:
    by_url.setdefault(request.url, []).append(request)
  for url, items in by_url.items():
    items = sorted(items, key=lambda r: r.start)
    start, end, indexes = max(0.0, items[0].start - margin), items[0].end + margin, [items[0].clip_index]
    for item in items[1:]:
      item_start = max(0.0, item.start - margin)
      if item_start - end <= merge_gap:
        end = max(end, item.end + margin)
        indexes.append(item.clip_index)
      else:
        segments.append(Segment(url, start, end, tuple(indexes)))
        start, end, indexes = item_start, item.end + margin, [item.clip_index]
    segments.append(Segment(url, start, end, tuple(indexes)))
  return segments
