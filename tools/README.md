# v0.5.0 additions

- `--http-evidence` records bounded response shapes, stock/time fields and error classes, not response bodies, cookies or query values.
- `verify-running.py` retains intermediate and best simultaneous coverage, while completion and success remain separate.
- GitHub Actions runs independent core and official merchant diagnostics; the strict live coverage check remains a separate gate.

# v0.4.0 verification tools

- `python tools/check-sources.py --events --report verification/live.json`: isolated public live API probes, nonzero exit on failure; add `--all` to inspect configured official adapters. Optional `--telegram` checks getMe only, not actual message delivery.
- `python tools/verify-running.py --require-merchants 58 --wait 600 --report verification/acceptance.json`: strict simultaneous fresh target-merchant coverage of a running service. Does not send messages or modify data.
- `python tools/browser-smoke.py --url http://127.0.0.1:8080 --screenshots verification/browser`: optional Playwright desktop/mobile checks, requires Chromium and running app.
- `python tools/probe-rendered.py --help`: optional public-page evidence collection for JS-rendered merchant pages. Does not change monitoring or place orders.
- See RELEASE-P4.md for actual test results. The following original handoff audit is historical, not current coverage.

# Initial handoff audit (2026-12-07)

The application and seed files are unchanged. Six original local unit tests pass. This handoff adds two diagnostic tools; neither changes the production database.

## Capture actual StockPing responses

On a machine with internet access, run `sh tools/probe-stockping.sh` (requires curl and tar). Upload the resulting `stockping-samples-*.tar.gz` for schema review. Each public GET is bounded by a time and size limit; there are no secrets or private account requests. A short SSE capture may end with exit 28 (timeout); inspect manifest.txt and bodies. A successful response is not yet proof of complete product coverage or correct observation timestamps.

The official StockPing introduction (https://meowvps.com/tools/stock/) and announcement (https://www.nodeseek.com/post-1088748-1) confirm the public read API, cursor-based events, long polling, SSE, and retained last known inventory when a merchant is offline. The actual response bodies could not be downloaded in this environment. Do not enable unverified live alerts in production.

The Buhuole API documentation (https://www.buhuole.com/api-docs) confirms the separate catalogue and inventory snapshot, original observation timestamps and slower refresh cadence. Its public read and citation permission does not automatically authorize bulk republication. It is not currently integrated into the app.

## Local coverage

Run `python tools/coverage.py` to count the bundled seed. For an existing SQLite file, use `python tools/coverage.py --db /path/to/radar.db --ttl 120`. The report is read-only and only describes local records. The 59 target merchants come from the handoff's source registry, not a complete list of all VPS providers. Only four have seed records. Of 72 records, 35 have a PID and 59 are special or historical. No seed record has verified stock. `baseline-coverage.json` contains the merchant-level report. A PID alone does not establish monitorability; locally fresh status is not equivalent to independently verified source freshness.

## Next implementation gate

Verify actual schema, pagination, merchant health, IDs, event cursor and observation timestamps. Then design explicit source mappings and import the authorized full catalogue, preserve all historical records, reconcile coverage gaps and test event replay. The existing guessed parser and stock notifications remain prototype-only. No claim of live integration or production readiness.

## v0.2 additions

`python tools/check-sources.py ppflight stockping kunai vmrack` runs a single live snapshot per selected adapter in a temporary database. It does not send Telegram messages or write production state. `sh tools/probe-sources.sh` captures bounded public samples from all four sources plus two known WHMCS PID pages. A nonzero diagnostic exit or missing stock signal indicates a source must be investigated, not that stock is sold out. The older StockPing-only probe remains available.

## rc.2 生产诊断

`python tools/check-sources.py stockping kunai ppflight --http-evidence --events --report /tmp/radar-live.json` 运行隔离的联网诊断，包含结构化 `runtime.transport`、`runtime.contracts` 和商家失败原因。`/api/diagnostics` 提供正在运行的实例的相同维度，不含凭据、配置 URL 或用户订阅。

`python tools/compare-production.py --before export.csv --after export-new.csv --report comparison.json` 比较两次真实导出；`quality_pass` 仅代表 ID 和明确库存字段一致，不代表库存覆盖已经达标。

rc.3: `Remaining merchant evidence` 保存各商家只读库存验证报告，包括 403 和缺少信号；`Live inventory acceptance` 对开发分支也运行五分钟联网采样。`verify-telegram.py --send-test --chat-id <你的已授权聊天ID>` 明确测试实际 Telegram API 并记录隔离模拟事件延迟，需用户主动授权，不能替代真实补货事件验证。
