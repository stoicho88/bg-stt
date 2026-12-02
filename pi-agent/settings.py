"""Read the agent's .env without treating comments as device names."""
import os
import shlex
from pathlib import Path


def load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        lexer = shlex.shlex(value.strip(), posix=True)
        lexer.whitespace = ""
        lexer.whitespace_split = True
        value = "".join(lexer).strip()
        os.environ.setdefault(key.strip(), value)
