# VPS Radar 0.4.0 — P4 reliability and acceptance

## Scope and result

This is a hardening release, not a declaration of production readiness. 58 target merchants remain registered; 84 bundled reference products (43 with PID) cover eight merchants. The original 72-product seed is byte-identical. Four additional DigitalVirt official reference products use explicit PID 34–37 and stable product links. Their reference prices and stock are not live observations.

## Fixes

- Persist unknown/conflicting observations with timestamps; prevent late replay from reviving invalid stock. Reconcile missing items only on completed snapshots, preserve product archives, protect newer event observations from snapshot races.
- Require a valid aggregate snapshot before opening the live stream; SSE and historical cursor recovery run independently. Detect cursor resets and expire stale stream health. Slow backup sources have an observation TTL of at least three poll intervals.
- Share merchant rate limits between official workers, respect Retry-After, constrain public redirects to registered hosts, reject mismatched WHMCS PID redirects, ignore hidden template content, and separate product-detail observations from directory observations.
- Exact DigitalVirt PID/slug mapping. Unknown or merely clickable buy buttons are not evidence of availability. VMRack and old WHMCS experimental workers remain disabled by default.
- Keep notification cancellation audit records on /stop, recheck pending status and current eligibility before sending. Telegram external-send/local-commit race cannot provide exactly-once delivery; concurrent unsubscribe cannot revoke an already in-flight send.
- Consolidate dashboard refresh, hide stale inventory on connection failure, add responsive filters and a detail-source filter. Distinguish HTTP liveness from inventory readiness, and count fresh direct observations even when not the winning source.
- Add isolated live API checks, strict live merchant coverage checks, optional JS-rendered public-page probes, browser regression checks, and CI Docker build/restart/browser tests.

## Evidence and limitations

| Check | Result |
| --- | --- |
| Python regression tests | 64/64 passed locally (48 previous + 16 new) |
| Local HTTP API | Passed |
| Core external source probes | FAILED: DNS errors for PPFlight, StockPing, KunAI, VMRack, OVH |
| Fresh target merchant coverage at live probe | 0/58; not evidence of upstream outage |
| Actual Telegram send | Not tested |
| Docker image | Not built in current environment; CLI absent |
| Browser smoke | Blocked by local environment navigation policy (ERR_BLOCKED_BY_ADMINISTRATOR) |
| GitHub Actions | Workflows supplied; not pushed or run |

See verification/offline-tests-p4.txt, verification/live-p4.json, verification/live-p4-core.log, verification/browser-p4.log. The partial expanded probe log is not a completed test. No external response is simulated as a live pass.

StockPing publishes coverage of 39 merchants, KunAI currently publishes 22; overlap and actual availability remain unverified. Do not add these numbers. VMRack's public static VPS pricing HTML lacks usable stock rows, LightLayer requires rendered content, EVOXT authenticated API is not connected, Nosla buy buttons are not stock signals. Direct coverage of all target merchants and historical product mappings remain incomplete. No bulk import from unverified third-party directories is performed.

Public references: https://meowvps.com/tools/stock/ ; https://www.ppflight.com/faq-page.html ; https://ai.ikunl.net/stock ; https://www.vmrack.net/zh-CN/pricing .

## Run and accept

Preserve the existing Compose project, .env and named volume; back up the database first. New installations copy .env.example to .env.

```
docker compose up -d --build
# Exit 1 until every target merchant has at least one fresh, validated product observation.
docker compose exec radar python tools/verify-running.py --require-merchants 58 --wait 600 --report /tmp/live-acceptance.json
docker compose cp radar:/tmp/live-acceptance.json ./live-acceptance.json
```

The threshold verifies simultaneous merchant coverage, not every package, independent-direct coverage, real restock events or end-to-end Telegram delivery. Run the isolated live diagnostic from an internet-enabled environment for source-level failures. Run CI browser and container tests and manually trigger Live inventory acceptance after pushing to GitHub. Production acceptance also needs real available/sold-out samples for each adapter, test restock delivery, correct product mapping and stable operational monitoring. Do not relax freshness or invent PID mappings to pass.
