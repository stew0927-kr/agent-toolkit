"""MCP stdio server tests (T-MCP-01~16)."""

from __future__ import annotations

import io
import json
import os
import unittest

import support
from py_codegraph.mcp import serve

PROJECT = {
    "a.py": "def load_config(path):\n    return path\n\n\ndef run():\n"
            "    return load_config('x')\n",
    "b.py": "import a\n\n\ndef caller():\n    return a.run()\n",
}


def ndjson(*messages) -> bytes:
    """Serialize messages as NDJSON bytes."""
    return b"".join(json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\n"
                    for msg in messages)


def run_server(root: str, data: bytes, *, framing: str = "auto") -> tuple:
    """Run the server over BytesIO and return (code, raw output)."""
    out = io.BytesIO()
    code = serve(root, os.path.join(root, ".codegraph", "codegraph.db"),
                 framing=framing, stdin=io.BytesIO(data), stdout=out)
    return code, out.getvalue()


def responses(raw: bytes) -> list:
    """Parse NDJSON server output."""
    return [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]


class TestMcp(unittest.TestCase):
    """T-MCP-01~16: protocol, tools, framing and robustness."""

    def test_initialize(self):
        """T-MCP-01: initialize returns protocol, capabilities and serverInfo."""
        with support.project(PROJECT) as root:
            code, raw = run_server(root, ndjson({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"}}))
            self.assertEqual(0, code)
            result = responses(raw)[0]["result"]
            self.assertEqual("2025-06-18", result["protocolVersion"])
            self.assertIn("tools", result["capabilities"])
            self.assertEqual("py-codegraph", result["serverInfo"]["name"])

    def test_tools_list(self):
        """T-MCP-02: three tools with required input schema fields."""
        with support.project(PROJECT) as root:
            _code, raw = run_server(root, ndjson({
                "jsonrpc": "2.0", "id": 2, "method": "tools/list"}))
            tools = responses(raw)[0]["result"]["tools"]
            names = [tool["name"] for tool in tools]
            self.assertEqual(["codegraph_explore", "codegraph_cycles",
                              "codegraph_affected"], names)
            for tool in tools:
                self.assertEqual("object", tool["inputSchema"]["type"])
                self.assertIn("properties", tool["inputSchema"])

    def test_explore_tool(self):
        """T-MCP-03: tools/call returns text content and isError false."""
        with support.project(PROJECT) as root:
            _code, raw = run_server(root, ndjson({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "codegraph_explore",
                           "arguments": {"query": "load_config"}}}))
            result = responses(raw)[0]["result"]
            self.assertFalse(result["isError"])
            self.assertEqual("text", result["content"][0]["type"])
            self.assertIn("load_config", result["content"][0]["text"])

    def test_notification_gets_no_response(self):
        """T-MCP-04: notifications are never answered."""
        with support.project(PROJECT) as root:
            code, raw = run_server(root, ndjson({
                "jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 9, "method": "ping"}))
            self.assertEqual(0, code)
            payload = responses(raw)
            self.assertEqual(1, len(payload))
            self.assertEqual(9, payload[0]["id"])

    def test_broken_json_recovers(self):
        """T-MCP-05: a parse error returns -32700 and the server continues."""
        with support.project(PROJECT) as root:
            data = b"{not json}\n" + ndjson({"jsonrpc": "2.0", "id": 5,
                                             "method": "ping"})
            _code, raw = run_server(root, data)
            payload = responses(raw)
            self.assertEqual(-32700, payload[0]["error"]["code"])
            self.assertIsNone(payload[0]["id"])
            self.assertEqual(5, payload[1]["id"])

    def test_unknown_method(self):
        """T-MCP-06: unknown methods return -32601."""
        with support.project(PROJECT) as root:
            _code, raw = run_server(root, ndjson({
                "jsonrpc": "2.0", "id": 6, "method": "no/such"}))
            self.assertEqual(-32601, responses(raw)[0]["error"]["code"])

    def test_text_matches_cli_formatter(self):
        """T-MCP-07: explore text equals the CLI formatter output."""
        with support.project(PROJECT) as root:
            _code, raw = run_server(root, ndjson({
                "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                "params": {"name": "codegraph_explore",
                           "arguments": {"query": "load_config"}}}))
            mcp_text = responses(raw)[0]["result"]["content"][0]["text"]
            code, cli_out, _err = support.run_main(
                ["explore", "load_config", "--root", root])
            self.assertEqual(0, code)
            self.assertEqual(cli_out, mcp_text)

    def test_crlf_blank_lines_and_partial_tail(self):
        """T-MCP-08: CRLF, blank lines and a final line without newline."""
        with support.project(PROJECT) as root:
            data = (b"\r\n" + ndjson({"jsonrpc": "2.0", "id": 1,
                                      "method": "ping"}).replace(b"\n", b"\r\n")
                    + b"\n" + json.dumps({"jsonrpc": "2.0", "id": 2,
                                          "method": "ping"}).encode())
            _code, raw = run_server(root, data)
            ids = [item["id"] for item in responses(raw)]
            self.assertEqual([1, 2], ids)

    def test_line_too_long(self):
        """T-MCP-09: an oversized line returns -32700 and serving continues."""
        with support.project(PROJECT) as root:
            big = b'{"jsonrpc":"2.0","id":1,"method":"ping","x":"' + b"a" * (1024 * 1024 + 10) + b'"}'
            data = big + b"\n" + ndjson({"jsonrpc": "2.0", "id": 2,
                                         "method": "ping"})
            _code, raw = run_server(root, data)
            payload = responses(raw)
            self.assertEqual(-32700, payload[0]["error"]["code"])
            self.assertEqual(2, payload[-1]["id"])

    def test_batch(self):
        """T-MCP-10: a batch array is answered with an array."""
        with support.project(PROJECT) as root:
            batch = [{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                     {"jsonrpc": "2.0", "method": "notifications/initialized"},
                     {"jsonrpc": "2.0", "id": 2, "method": "ping"}]
            data = json.dumps(batch).encode() + b"\n"
            _code, raw = run_server(root, data)
            payload = responses(raw)[0]
            self.assertIsInstance(payload, list)
            self.assertEqual([1, 2], [item["id"] for item in payload])

    def test_content_length_framing(self):
        """T-MCP-11: Content-Length header blocks are accepted."""
        with support.project(PROJECT) as root:
            body = json.dumps({"jsonrpc": "2.0", "id": 3,
                               "method": "ping"}).encode()
            data = b"Content-Length: %d\r\n\r\n" % len(body) + body
            _code, raw = run_server(root, data)
            self.assertEqual(3, responses(raw)[0]["id"])

    def test_stdout_is_pure_json(self):
        """T-MCP-12: every stdout line parses as JSON."""
        with support.project(PROJECT) as root:
            _code, raw = run_server(root, ndjson(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}))
            for line in raw.decode("utf-8").splitlines():
                if line.strip():
                    json.loads(line)

    def test_missing_database_exits_4(self):
        """T-MCP-13: no index → exit 4 with a stderr message."""
        with support.temp_dir() as root:
            code = serve(root, os.path.join(root, ".codegraph", "codegraph.db"),
                         stdin=io.BytesIO(b""), stdout=io.BytesIO())
            self.assertEqual(4, code)

    def test_target_and_targets_conflict(self):
        """T-MCP-14: target plus targets is -32602."""
        with support.project(PROJECT) as root:
            _code, raw = run_server(root, ndjson({
                "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "codegraph_affected",
                           "arguments": {"target": "a.py",
                                         "targets": ["b.py"]}}}))
            self.assertEqual(-32602, responses(raw)[0]["error"]["code"])

    def test_cycles_clean_field(self):
        """T-MCP-15: cycles reports clean and counts."""
        files = {"x.py": "import y\n", "y.py": "import x\n"}
        with support.project(files) as root:
            _code, raw = run_server(root, ndjson({
                "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                "params": {"name": "codegraph_cycles", "arguments": {}}}))
            content = responses(raw)[0]["result"]["content"]
            flags = json.loads(content[1]["text"])
            self.assertFalse(flags["clean"])
            self.assertEqual(1, flags["counts"]["hard"])
            self.assertTrue(content[0]["text"].startswith("py-codegraph cycles"))

    def test_partial_read_assembly(self):
        """T-MCP-16: a byte-dribbled request is assembled into one message."""
        class Dribble:
            """Stream that returns one byte per read."""
            def __init__(self, data):
                """Store the payload."""
                self.data = data
                self.pos = 0

            def read1(self, _n=65536):
                """Return one byte at a time."""
                if self.pos >= len(self.data):
                    return b""
                chunk = self.data[self.pos:self.pos + 1]
                self.pos += 1
                return chunk

            def read(self, n):
                """Return at most n bytes."""
                chunk = self.data[self.pos:self.pos + n]
                self.pos += len(chunk)
                return chunk

        with support.project(PROJECT) as root:
            data = json.dumps({"jsonrpc": "2.0", "id": 77,
                               "method": "ping"}).encode() + b"\n"
            out = io.BytesIO()
            code = serve(root, os.path.join(root, ".codegraph", "codegraph.db"),
                         stdin=Dribble(data), stdout=out)
            self.assertEqual(0, code)
            payload = responses(out.getvalue())
            self.assertEqual(77, payload[0]["id"])

    def test_cli_mcp_serve_missing_db(self):
        """mcp-serve exits 4 through the CLI when the DB is absent."""
        with support.temp_dir() as root:
            code, _out, err = support.run_main(["mcp-serve", "--root", root])
            self.assertEqual(4, code)
            self.assertIn("E_DB_MISSING", err)


if __name__ == "__main__":
    unittest.main()
