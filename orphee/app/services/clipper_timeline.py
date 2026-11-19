def offset_contents(contents: list[dict], offset: float) -> list[dict]:
  """Convertit les segments de secondes-dans-le-fichier téléchargé en
  secondes-dans-la-vidéo-source, en ajoutant le début de la plage demandée.
  """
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
  """Même conversion pour la transcription stockée au niveau de la source."""
  if not offset:
    return words
  return [{**w, "start": w["start"] + offset, "end": w["end"] + offset} for w in words]
