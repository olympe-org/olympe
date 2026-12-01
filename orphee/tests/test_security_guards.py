"""Guards against the same kind of flaw coming back. They read the code: nothing is run."""
import ast
import re

import security_inventory as inventory
from security_reviewed import BUILT_SQL, PROGRAMS


def test_no_shell_no_eval_no_unsafe_loading():
  assert inventory.forbidden() == []


def test_every_program_started_by_the_code_has_been_reviewed():
  assert dict(inventory.programs()) == PROGRAMS


def test_every_assembled_sql_has_been_reviewed():
  new = inventory.built_sql() - BUILT_SQL
  assert not new, f"SQL assemblé non relu (d'où vient la valeur insérée ?) : {sorted(new)}"


def test_yt_dlp_commands_are_only_built_by_command():
  """The word "yt-dlp" as a program name appears in ONE place: the builder that adds `--`."""
  places = []
  for path, tree in inventory.sources():
    for node in ast.walk(tree):
      if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
        first = node.elts[0]
        if isinstance(first, ast.Constant) and first.value == "yt-dlp":
          places.append(path)
      if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "yt-dlp":
        places.append(path)
  assert places == ["services/yt_dlp.py"]


def test_every_reader_of_a_link_goes_through_the_gate():
  tree = dict(inventory.sources())["services/yt_dlp.py"]
  functions = {n.name: ast.unparse(n) for n in tree.body if isinstance(n, ast.AsyncFunctionDef)}
  for name in ("download", "get_video_info", "get_source_info"):
    assert "check_link(" in functions[name], name
  callers = {name for name, text in functions.items() if re.search(r"\bcommand\(", text)}
  assert callers == {"download", "_read_info", "search_entries"}       # _read_info: only the two gated readers
  assert {n for n, text in functions.items() if re.search(r"\b_read_info\(", text) and n != "_read_info"} == {
    "get_video_info", "get_source_info"}
