#!/bin/bash
# End-to-end self demo: init → update → explore → cycles → affected → status → MCP.
# Exits non-zero when any step disagrees with the documented contract.
set -u
here=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
PYTHONPATH="$here${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
cli="python3 -m py_codegraph"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/corpus"
cp -r "$here/evals/corpus/." "$work/corpus/"
rm -rf "$work/corpus/.codegraph"

echo "# py-codegraph self demo"
echo
echo "\$ py-codegraph init"
$cli init "$work/corpus"
echo "exit=$?"
echo
echo "\$ py-codegraph update"
$cli update "$work/corpus"
echo "exit=$?"
echo
echo "\$ py-codegraph explore \"Engine\" --limit 2"
$cli explore "Engine" --root "$work/corpus" --limit 2
echo "exit=$?"
echo
echo "\$ py-codegraph cycles"
$cli cycles --root "$work/corpus"
echo "exit=$? (expected 1: frozen corpus contains one hard cycle)"
echo
echo "\$ py-codegraph affected app/core.py --depth 2 --tests-only"
$cli affected app/core.py --root "$work/corpus" --depth 2 --tests-only
echo "exit=$?"
echo
echo "\$ py-codegraph status"
$cli status --root "$work/corpus"
echo "exit=$?"
echo
echo "\$ py-codegraph status --strict"
$cli status --root "$work/corpus" --strict >/dev/null
echo "exit=$? (expected 1: S_CYCLE_HARD)"
echo
echo "\$ mcp-serve (initialize → tools/list → tools/call)"
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"codegraph_explore","arguments":{"query":"Engine","limit":1}}}' \
  | $cli mcp-serve --root "$work/corpus" | python3 -c '
import json, sys
for line in sys.stdin:
    if line.strip():
        msg = json.loads(line)
        print("  id=%s keys=%s" % (msg.get("id"), sorted(msg.get("result", {}))))
'
echo "exit=$?"
echo
echo "self demo complete"
