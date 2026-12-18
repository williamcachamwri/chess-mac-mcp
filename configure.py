"""Generate client settings or merge them without touching unrelated servers."""

import json
import os
import shutil
import sys
import tempfile
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILL = Path(".agents/skills/chess-mac/SKILL.md")
NAME = "chess_mac"
server = {"command": str(ROOT / ".venv/bin/python"), "args": [str(ROOT / "server.py")]}
table = (
    "[mcp_servers.chess_mac]\ncommand = "
    + json.dumps(server["command"])
    + "\nargs = "
    + json.dumps(server["args"])
    + "\nstartup_timeout_sec = 30\ntool_timeout_sec = 90\n"
)


def configure(base, project=False):
    codex = base / ".codex/config.toml"
    agy = base / (
        ".agents/mcp_config.json" if project else ".gemini/config/mcp_config.json"
    )
    skill = base / SKILL
    for p in (codex, agy, skill):
        if p.is_symlink():
            raise ValueError(f"Refusing to replace a symlink: {p}")
    old = codex.read_text() if codex.exists() else ""
    data = json.loads(agy.read_text() or "{}") if agy.exists() else {}
    existing = tomllib.loads(old).get("mcp_servers", {}).get(NAME)
    servers = data.setdefault("mcpServers", {})
    plan = {}
    if existing is None:
        plan[codex] = old.rstrip() + "\n\n" + table if old else table
        tomllib.loads(plan[codex])
    elif any(existing.get(k) != v for k, v in server.items()):
        raise ValueError(f"Existing {NAME} points elsewhere in {codex}")
    if NAME not in servers:
        servers[NAME] = server
        plan[agy] = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    elif any(servers[NAME].get(k) != v for k, v in server.items()):
        raise ValueError(f"Existing {NAME} points elsewhere in {agy}")
    content = (ROOT / SKILL).read_text()
    if not skill.exists() or skill.read_text() != content:
        plan[skill] = content
    pending = {}
    try:
        for p, value in plan.items():
            p.parent.mkdir(exist_ok=True, parents=True)
            with tempfile.NamedTemporaryFile(dir=p.parent, mode="w", delete=False) as f:
                pending[p] = Path(f.name)
                f.write(value)
        for p in pending:
            if p.exists():
                shutil.copy2(p, p.with_name(p.name + f".backup-{time.time_ns()}"))
        for p, t in pending.items():
            os.replace(t, p)
    finally:
        for t in pending.values():
            t.unlink(missing_ok=True)
    for p in (codex, agy, skill):
        print("OK", p)


if __name__ == "__main__":
    if sys.argv[1:] == ["--project"]:
        configure(ROOT, True)
    elif sys.argv[1:] == ["--user"]:
        configure(Path.home())
    else:
        sys.exit("Choose --project or --user")
