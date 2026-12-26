"""Fast stdio front for the multiCAD-MCP server (standard library only).

Importing the MCP libraries can take over a minute on a busy PC, and MCP clients
give up after 30-60 seconds. This front starts at once, answers the opening
handshake from the replies saved in handshake.json, and passes everything else
to the real server, which loads behind it. The saved replies are refreshed from
the real server on every run.
"""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, BinaryIO, Dict, List

HANDSHAKE = Path(__file__).with_name("handshake.json")
CACHED = {"initialize", "tools/list", "prompts/list", "resources/list"}
# Must match mcp.shared.version.SUPPORTED_PROTOCOL_VERSIONS (checked by a test).
PROTOCOLS = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]


def _load(path: Path) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(path: Path, replies: Dict[str, Any]) -> None:
    # Two copies of the server can run at once, so replace the file atomically.
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        text = json.dumps(replies, indent=1, sort_keys=True) + "\n"
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    except OSError as e:
        print(f"Could not save {path}: {e}", file=sys.stderr)


def _parse(line: bytes) -> Dict[str, Any]:
    try:
        msg = json.loads(line)
    except ValueError:
        return {}
    return msg if isinstance(msg, dict) else {}


def run(command: List[str], path: Path, stdin: BinaryIO, stdout: BinaryIO) -> int:
    """Relay MCP messages between the client and `command`; return its exit code."""
    replies = _load(path)
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert child.stdin and child.stdout
    lock = threading.Lock()
    waiting: Dict[Any, str] = {}  # request id -> cacheable method
    answered = set()  # request ids already answered from the saved replies

    def send(line: bytes) -> None:
        with lock:
            stdout.write(line)
            stdout.flush()

    def from_client() -> None:
        try:
            for line in stdin:
                msg = _parse(line)
                method, params = msg.get("method"), msg.get("params") or {}
                if method in CACHED and "id" in msg and not params.get("cursor"):
                    waiting[msg["id"]] = method
                    if method in replies:
                        result = dict(replies[method])
                        if method == "initialize":
                            asked = params.get("protocolVersion")
                            result["protocolVersion"] = (
                                asked if asked in PROTOCOLS else PROTOCOLS[-1]
                            )
                        answered.add(msg["id"])
                        reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
                        send(json.dumps(reply).encode() + b"\n")
                child.stdin.write(line)
                child.stdin.flush()
            child.stdin.close()
        except (OSError, ValueError):
            pass  # the server has exited; run() returns its exit code
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()

    threading.Thread(target=from_client, daemon=True).start()

    for line in child.stdout:
        msg = _parse(line)
        method = None if "method" in msg else waiting.pop(msg.get("id"), None)
        if method and "result" in msg:
            result = dict(msg["result"])
            result.pop("protocolVersion", None)
            if replies.get(method) != result:
                replies[method] = result
                _save(path, replies)
        if method and msg["id"] in answered:
            answered.discard(msg["id"])
            continue
        send(line)
    return child.wait()


def main() -> None:
    """Run server.py behind the fast front, then exit with its exit code."""
    server = str(Path(__file__).with_name("server.py"))
    code = run(
        [sys.executable, server, "--direct"],
        HANDSHAKE,
        sys.stdin.buffer,
        sys.stdout.buffer,
    )
    # The reader thread may still be blocked on stdin, which would hang a normal exit.
    os._exit(code)
