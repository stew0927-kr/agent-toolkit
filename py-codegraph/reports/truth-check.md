# truth.json 검증 결과

- 검사 75건: **통과 75 / 실패 0**
- 입력: `/workspace/handoffs/🔎-검증-2-py-codegraph-감사/fixtures/truth.json` (CPython 3.12 오라클 34/34 기반)

| 검사 | 결과 | 비고 |
|---|---|---|
| cycle:cyc_true:exit | PASS | expected 1 got 1 |
| cycle:cyc_true:scc:cyc_true.a | PASS |  |
| cycle:cyc_true:scc:cyc_true.b | PASS |  |
| cycle:cyc_typeonly:exit | PASS | expected 0 got 0 |
| cycle:cyc_reexport:exit | PASS | expected 0 got 0 |
| cycle:cyc_self:exit | PASS | expected 0 got 0 |
| cycle:cyc_annotation:exit | PASS | expected 1 got 1 |
| edge:app.api.boot->app.core.Engine | PASS | kinds=['call'] |
| edge:app.core.Engine._spin->app.util.parse | PASS | kinds=['call'] |
| edge:app.sub.inner.Thing.wrap->app.core.Engine | PASS | kinds=['call'] |
| edge:app.sub.inner.Thing.clean->app.util.parse | PASS | kinds=['call'] |
| edge:app.sub.deeper.leaf.leaf_parse->app.util.parse | PASS | kinds=['call'] |
| edge:app.names.star_use->app.util.foo_bar | PASS | kinds=['call'] |
| edge:app.names.alias_use->app.util.parse | PASS | kinds=['call'] |
| edge:app.methods.Service.save->app.methods.Service._write | PASS | kinds=['call'] |
| edge:app.methods.Reporter.use->app.methods.report | PASS | kinds=['call'] |
| edge:app.dyn.dispatch:no-call | PASS |  |
| edge:app.dyn.run_registry->app.dyn._registry | PASS | kinds=['call'] |
| edge:app.dyn.via_map->app.util.parse | PASS | kinds=['reference'] |
| edge:app.dyn.deferred->app.util.parse | PASS | kinds=['call'] |
| edge:app.cycle_b.call_use_b->app.typing_only.use_b | PASS | kinds=['call'] |
| edge:app.typing_only.use_b->app.cycle_b.BThing | PASS | kinds=['annotation'] |
| false-positive:app.methods.Reporter.use!->app.methods.Reporter.report | PASS |  |
| false-positive:app.methods.Shadow.run!->app.util.parse | PASS |  |
| false-positive:app.dyn.dispatch!->app.util.parse | PASS |  |
| false-positive:app.dyn.via_lambda!->app.util.parse | PASS |  |
| false-positive:app.other.parse!->app.util.parse | PASS |  |
| fts:hit:parse | PASS |  |
| fts:hit:Engine | PASS |  |
| fts:hit:foo_bar | PASS |  |
| fts:hit:getHTTPResponse | PASS |  |
| fts:hit:URLParser | PASS |  |
| fts:hit:한글함수 | PASS |  |
| fts:hit:한글클래스 | PASS |  |
| fts:hit:leaf_parse | PASS |  |
| fts:safe:'foo(bar)' | PASS |  |
| fts:safe:'"unbalanced' | PASS |  |
| fts:safe:'a AND b' | PASS |  |
| fts:safe:'c++' | PASS |  |
| fts:safe:'def f(x):' | PASS |  |
| fts:safe:'*' | PASS |  |
| fts:safe:'-x' | PASS |  |
| fts:safe:'NEAR(a b)' | PASS |  |
| fts:safe:'^start' | PASS |  |
| fts:safe:'colname:value' | PASS |  |
| fts:safe:'x" OR 1=1; DROP TABLE nodes; --' | PASS |  |
| fts:safe:"'; DELETE FROM edges; --" | PASS |  |
| fts:safe:'' | PASS |  |
| fts:safe:'   ' | PASS |  |
| fts:safe:'한글 검색' | PASS |  |
| fts:safe:'a\x00b' | PASS |  |
| fts:safe:"' OR '1'='1" | PASS |  |
| orphans:gone:user_fn | PASS |  |
| orphans:gone:user_cls | PASS |  |
| orphans:gone:user.py | PASS |  |
| orphans:kept:base_fn | PASS |  |
| orphans:kept:BaseOnly | PASS |  |
| orphans:dangling-edges | PASS | 0 |
| orphans:fts-rows | PASS | 4/4 |
| orphans:status-strict | PASS | ["W_ORPHAN_SYMBOLS"] |
| paths:indexed:dir with space/mod_space.py | PASS |  |
| paths:indexed:한글디렉토리/모듈.py | PASS |  |
| paths:indexed:pct%dir/hash#file.py | PASS |  |
| paths:indexed:amp&dir/x.py | PASS |  |
| paths:indexed:plus+dir/eq=file.py | PASS |  |
| paths:indexed:CamelDir/Mixed.py | PASS |  |
| paths:indexed:lower/mixed.py | PASS |  |
| paths:no-backslash | PASS | converted=[] missing=[] |
| paths:backslash-literal | PASS | back\slash.py |
| paths:distinct-case | PASS |  |
| parse:indexed:good.py | PASS |  |
| parse:indexed:bad_encoding.py | PASS |  |
| parse:failed:bad_syntax.py | PASS |  |
| parse:failed:py2_only.py | PASS |  |
| parse:init-survived | PASS | 5 |
