#!/usr/bin/env python3
"""Print the current registered support scope; no network access."""
import pathlib
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import registry
import radar_config as policy

def render():
    rows = registry.REGISTRY
    lines = [
        '# Current merchant support',
        '',
        f'{len(rows)} active, {sum(bool(v.get("aggregate")) for v in rows.values())} aggregate, {len(registry.RETIRED)} retired.',
        'Registered scope does not guarantee current live inventory.',
        '',
        '| ID | Merchant | Adapter | Aggregate |',
        '| --- | --- | --- | --- |',
    ]
    for key, item in sorted(rows.items()):
        lines.append(f'| {key} | {item.get("display_name", item["name"])} | {item["adapter"]} | {"yes" if item.get("aggregate") else "no"} |')
    return '\n'.join(lines) + '\n'

if __name__ == '__main__':
    print(render(), end='')
