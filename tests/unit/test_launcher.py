"""Tests for the fast stdio front, using a small fake server."""

import json
import os
import subprocess
import sys
import threading

from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS

from launcher import PROTOCOLS, run

FAKE_SERVER = """
import json, sys
go = sys.argv[1]
import os, time
while not os.path.exists(go): time.sleep(0.02)
for line in sys.stdin:
    m = json.loads(line)
    if "id" in m:
        r = {"from": "server", "method": m["method"], "protocolVersion": "x"}
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


class Session:
    """Drives run() over real pipes; the fake server waits until ready() is called."""

    def __init__(self, tmp_path):
        self.go = tmp_path / "go"
        self.cache = tmp_path / "handshake.json"
        script = tmp_path / "fake.py"
        script.write_text(FAKE_SERVER)
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        self.stdin, self.stdout = os.fdopen(in_w, "wb"), os.fdopen(out_r, "rb")
        client_in, client_out = os.fdopen(in_r, "rb"), os.fdopen(out_w, "wb")

        def target():
            command = [sys.executable, str(script), str(self.go)]
            self.code = run(command, self.cache, client_in, client_out)
            client_out.close()

        self.thread = threading.Thread(target=target, daemon=True)

    def ask(self, id_, method, **params):
        msg = {"jsonrpc": "2.0", "id": id_, "method": method, "params": params}
        self.stdin.write(json.dumps(msg).encode() + b"\n")
        self.stdin.flush()

    def ready(self):
        self.go.touch()

    def finish(self):
        self.stdin.close()
        lines = [json.loads(x) for x in self.stdout]
        self.thread.join(10)
        return lines


def test_answers_handshake_before_server_is_ready(tmp_path):
    s = Session(tmp_path)
    s.cache.write_text(json.dumps({"initialize": {"a": 1}, "tools/list": {"b": 2}}))
    s.thread.start()
    s.ask(0, "initialize", protocolVersion="2025-06-18")
    s.ask(1, "tools/list")
    first = [json.loads(s.stdout.readline()) for _ in range(2)]
    assert first[0]["result"] == {"a": 1, "protocolVersion": "2025-06-18"}
    assert first[1]["result"] == {"b": 2}

    s.ask(2, "tools/call", name="x")
    s.ready()
    rest = s.finish()
    # The server's own handshake replies are dropped; the tool call comes through.
    assert [m["id"] for m in rest] == [2]
    assert s.code == 0
    # ...and they refresh the saved copy.
    assert json.loads(s.cache.read_text())["tools/list"]["from"] == "server"


def test_first_run_passes_through_and_saves(tmp_path):
    s = Session(tmp_path)
    s.ready()
    s.thread.start()
    s.ask("a", "initialize", protocolVersion="2025-06-18")
    s.ask("b", "tools/list", cursor="page2")
    assert [m["id"] for m in s.finish()] == ["a", "b"]
    assert list(json.loads(s.cache.read_text())) == ["initialize"]


def test_unknown_protocol_gets_latest(tmp_path):
    s = Session(tmp_path)
    s.cache.write_text(json.dumps({"initialize": {}}))
    s.thread.start()
    s.ask(0, "initialize", protocolVersion="2099-01-01")
    reply = json.loads(s.stdout.readline())
    assert reply["result"]["protocolVersion"] == PROTOCOLS[-1]
    s.ready()
    s.finish()


def test_server_crash_ends_the_front(tmp_path):
    code = run(
        [sys.executable, "-c", "raise SystemExit(3)"],
        tmp_path / "h.json",
        subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(1)"], stdout=subprocess.PIPE
        ).stdout,
        open(os.devnull, "wb"),
    )
    assert code == 3


def test_protocol_list_matches_installed_sdk():
    assert PROTOCOLS == SUPPORTED_PROTOCOL_VERSIONS
