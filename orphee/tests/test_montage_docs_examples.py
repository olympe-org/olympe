"""Les scènes d'exemple de la documentation du front
(orphee/docs/montage_scene_v1.md, blocs précédés de `<!-- scene-example -->`)
doivent toujours être acceptées par la validation."""
import json
import os
import re

import pytest

from app.montage.limits import SceneLimits
from app.montage.validation import parse_scene

DOC = os.path.join(os.path.dirname(__file__), "..", "docs", "montage_scene_v1.md")
_BLOCK = re.compile(r"<!-- scene-example -->\s*```json\n(.*?)```", re.DOTALL)


def _examples() -> list[str]:
  with open(DOC, encoding="utf-8") as f:
    return _BLOCK.findall(f.read())


def test_doc_has_the_six_scene_examples():
  assert len(_examples()) == 6


@pytest.mark.parametrize("index", range(6))
def test_doc_example_is_a_valid_scene(index):
  parse_scene(json.loads(_examples()[index]), SceneLimits())
