"""
One-command helper to register forsale-mcp with common MCP clients.

It does NOT install Python deps (use `uv` or `pip install -r requirements.txt`);
it only writes/updates the `mcpServers` block in detected client configs so you
can start using the server after a restart.

    python install.py            # write configs for detected clients
    python install.py --print    # just print the config block
"""

import json
import os
import sys
from pathlib import Path

HERE = str(Path(__file__).resolve().parent)


def server_block(command="uv"):
    if command == "uv":
        args = ["run", "--directory", HERE, "server.py"]
    else:
        args = [os.path.join(HERE, "server.py")]
    return {
        "command": command,
        "args": args,
        "env": {"PYTHONIOENCODING": "utf-8"},
    }


def client_config_paths():
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA", home))
    return {
        "Claude Desktop": appdata / "Claude" / "claude_desktop_config.json",
        "Cursor": home / ".cursor" / "mcp.json",
        "Windsurf": home / ".codeium" / "windsurf" / "mcp_config.json",
    }


def upsert(path: Path, block: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        cfg = {}
        if path.exists():
            try:
                cfg = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                cfg = {}
        cfg.setdefault("mcpServers", {})["forsale"] = block
        path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        return True
    except Exception as e:
        print(f"   ! could not write {path}: {e}")
        return False


def main():
    command = "uv"
    if sys.platform == "win32" and os.system("where uv >NUL 2>&1") != 0:
        command = sys.executable  # fall back to current python
    elif sys.platform != "win32" and os.system("command -v uv >/dev/null 2>&1") != 0:
        command = sys.executable
    block = server_block(command)

    if "--print" in sys.argv:
        print(json.dumps({"mcpServers": {"forsale": block}}, indent=2))
        return

    print(f"forsale-mcp at: {HERE}\nusing command: {command}\n")
    found = False
    for name, path in client_config_paths().items():
        if path.exists() or path.parent.exists():
            found = True
            if upsert(path, block):
                print(f"[OK] {name}: {path}")
    if not found:
        print("No known MCP clients detected. Add this block manually:\n")
        print(json.dumps({"mcpServers": {"forsale": block}}, indent=2))
    else:
        print("\nDone. Restart your MCP client to load the 'forsale' server.")


if __name__ == "__main__":
    main()
