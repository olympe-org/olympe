def offset_contents(contents: list[dict], offset: float) -> list[dict]:
  """Converts segments from seconds in the downloaded file to seconds in the source video."""
  if not offset:
    return contents
  return [
    {
      **content,
      "segments": [
        {**seg, "start": seg["start"] + offset, "end": seg["end"] + offset}
        for seg in content["segments"]
      ],
    }
    for content in contents
  ]


def offset_words(words: list[dict], offset: float) -> list[dict]:
  """The same conversion for the transcript stored on the source."""
  if not offset:
    return words
  return [{**w, "start": w["start"] + offset, "end": w["end"] + offset} for w in words]
