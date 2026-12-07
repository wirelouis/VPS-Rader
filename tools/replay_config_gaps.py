#!/usr/bin/env python3
"""Re-evaluate a diagnostic export locally, using the production spec parser.

Does not access the network, modify the database or upload the supplied export.
Counts refer to the exact baseline population, not new live inventory.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import catalog_display
import catalog_quality

FIELDS = ('cpu', 'ram_mb', 'disk_gb', 'bandwidth_mbps', 'traffic_gb')


def replay(export):
    gaps = export.get('product_gaps', export)
    rows = gaps['missing_specs']
    if not isinstance(rows, list):
        raise ValueError('missing_specs must be a list')
    declared = gaps.get('missing_specs_total', len(rows))
    if declared != len(rows):
        raise ValueError(f'incomplete baseline: {len(rows)} records of {declared}')
    if len({r['id'] for r in rows}) != len(rows):
        raise ValueError('duplicate baseline product IDs')
    totals = Counter()
    by_merchant = defaultdict(Counter)
    result = []
    for r in rows:
        raw = r.get('raw_configuration') or {}
        p = {k: r.get(k, '') for k in ('id','merchant','name','kind','pid','region')}
        p.update(url=r.get('product_url',''), specs=raw.get('specs',''),
                 traffic=raw.get('traffic',''), spec_structured=raw.get('structured',{}))
        before = set(r['fields'])
        if not before or not before <= set(FIELDS):
            raise ValueError(f'invalid missing fields for {p["id"]}')
        after = set()
        source = ''
        if catalog_quality.non_vps(p):
            outcome = 'excluded_non_vps'
        elif not raw:
            # Redacted custom-source records are not reproducible.
            outcome = 'redacted'
            after = before.copy()
        else:
            s = catalog_display.product_specs(p)
            source = s.get('reference_url','')
            after = {k for k in FIELDS if s.get(k) is None}
            if s.get('traffic_unlimited'):
                after.discard('traffic_gb')
            if after - before:
                outcome = 'regression'
            elif not after:
                outcome = 'complete'
            elif after < before:
                outcome = 'partial'
            else:
                outcome = 'unchanged'
        totals[outcome] += 1
        totals['still_missing'] += bool(after)
        by_merchant[p['merchant']][outcome] += 1
        by_merchant[p['merchant']]['still_missing'] += bool(after)
        result.append(dict(id=p['id'],merchant=p['merchant'],name=p['name'],
                           missing_before=sorted(before),missing_after=sorted(after),
                           outcome=outcome,reference_url=source))
    return dict(baseline=len(rows),summary=dict(totals),
                by_merchant={k:dict(v) for k,v in sorted(by_merchant.items())},products=result)


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('export',type=Path)
    parser.add_argument('--summary',action='store_true',help='omit per-product results')
    args=parser.parse_args()
    report=replay(json.loads(args.export.read_text(encoding='utf-8')))
    if args.summary:
        report.pop('products')
    print(json.dumps(report,ensure_ascii=False,indent=2))
