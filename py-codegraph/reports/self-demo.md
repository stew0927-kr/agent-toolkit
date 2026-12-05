# py-codegraph self demo

$ py-codegraph init
py-codegraph init · 32 files indexed (32 added, 33 edges)
exit=0

$ py-codegraph update
py-codegraph update · added 0 changed 0 deleted 0 same 32
exit=0

$ py-codegraph explore "Engine" --limit 2
py-codegraph explore "Engine" · 2/2 hits · idx 2026-12-04T18:38:29Z
1 cls  app.core.Engine  app/core.py:7
   <- app/api.py:5 boot, app/sub/inner.py:7 wrap, tests/test_core.py:7 test_engine_round_trip
   : annotations.py:8 boot, annotations.py:8 boot, annotations.py:8 boot
   @ app/core.py · 4fn 1cls · import: __future__, .util · imported_by 3
2 fn  tests.test_core.test_engine_round_trip  tests/test_core.py:7  def test_engine_round_trip()
   -> app.core.Engine, app.util.parse
   @ tests/test_core.py · 1fn 0cls · import: app, app.util
exit=0

$ py-codegraph cycles
py-codegraph cycles · 1 cycles (hard 1, package-init 0) · self-import 0(무시)
C1 hard (2 modules)
  cyc/a.py:3  → cyc/b.py
  cyc/b.py:3  → cyc/a.py
exit 1
exit=1 (expected 1: frozen corpus contains one hard cycle)

$ py-codegraph affected app/core.py --depth 2 --tests-only
py-codegraph affected app/core.py · 1 tests, 0 sources (depth 2)
tests (1)
  tests/test_core.py           d1 via tests/test_core.py:9 test_engine_round_trip
exit=0

$ py-codegraph status
py-codegraph status · problems · files 32 nodes 97 edges 33
  warning S_PARSE_FAILED         parse.failed=1
  error  S_CYCLE_HARD           hard=1
  warning W_ORPHAN_SYMBOLS       orphans=30
  parse.failed=1 (broken.py)
exit 0
exit=0

$ py-codegraph status --strict
exit=1 (expected 1: S_CYCLE_HARD)

$ mcp-serve (initialize → tools/list → tools/call)
  id=1 keys=['capabilities', 'instructions', 'protocolVersion', 'serverInfo']
  id=2 keys=['tools']
  id=3 keys=['content', 'isError']
exit=0

self demo complete
