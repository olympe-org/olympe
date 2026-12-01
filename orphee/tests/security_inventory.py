"""Reads the code of app/ and lists what could open an injection. `python tests/security_inventory.py`
prints the current inventory (to update the reviewed one, AFTER reviewing each new line)."""
import ast
import collections
import os
import re

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app")
_SQL = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|WITH)\b[\s\S]*?\b(FROM|INTO|SET|SELECT|VALUES)\b|\bWHERE\b|\bORDER BY\b")


def sources():
  for root, _, files in os.walk(APP):
    for name in sorted(files):
      if name.endswith(".py"):
        path = os.path.join(root, name)
        yield os.path.relpath(path, APP), ast.parse(open(path, encoding="utf-8").read())


def _name(call: ast.Call) -> str:
  return ast.unparse(call.func)


def programs() -> collections.Counter:
  """(file, first words of the command) for every program the code starts."""
  found = collections.Counter()
  for path, tree in sources():
    for node in ast.walk(tree):
      if isinstance(node, ast.Call) and _name(node).endswith("create_subprocess_exec"):
        words = []
        for arg in node.args[:5]:
          words.append(arg.value if isinstance(arg, ast.Constant) else ast.unparse(arg))
          if isinstance(arg, ast.Starred) or (isinstance(arg, ast.Constant) and str(arg.value) in ("ffmpeg", "ffprobe")):
            break
          if not isinstance(arg, ast.Constant) or arg.value not in ("nice", "-n"):
            break
        found[(path, " ".join(str(w) for w in words))] += 1
  return found


FORBIDDEN_CALLS = ("os.system", "os.popen", "eval", "exec", "create_subprocess_shell", "pickle.loads", "pickle.load",
                   "yaml.load", "marshal.loads", "subprocess.run", "subprocess.Popen", "subprocess.call", "subprocess.check_output")


def forbidden() -> list:
  found = []
  for path, tree in sources():
    for node in ast.walk(tree):
      if isinstance(node, ast.Call):
        name = _name(node)
        if name in FORBIDDEN_CALLS or name.endswith(".create_subprocess_shell") or any(
            k.arg == "shell" and not (isinstance(k.value, ast.Constant) and k.value.value is False) for k in node.keywords):
          found.append((path, node.lineno, name))
  return found


def built_sql() -> set:
  """(file, what is inserted) for every SQL text assembled in the code instead of written whole."""
  found = set()
  for path, tree in sources():
    for node in ast.walk(tree):
      parts, text = [], ""
      if isinstance(node, ast.JoinedStr):
        text = "".join(v.value for v in node.values if isinstance(v, ast.Constant))
        parts = [ast.unparse(v.value) for v in node.values if isinstance(v, ast.FormattedValue)]
      elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mod, ast.Add)):
        if isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
          text, parts = node.left.value, [ast.unparse(node.right)]
      elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("format", "replace")
            and isinstance(node.func.value, ast.Constant) and isinstance(node.func.value.value, str)):
        text, parts = node.func.value.value, [ast.unparse(a) for a in node.args] + [ast.unparse(k.value) for k in node.keywords]
      if parts and _SQL.search(text):
        found.update((path, part) for part in parts)
  return found


if __name__ == "__main__":
  for key, count in sorted(programs().items()):
    print("PROGRAM", key, count)
  for item in sorted(built_sql()):
    print("SQL", item)
