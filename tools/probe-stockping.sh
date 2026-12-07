#!/bin/sh
# Collect public, read-only API responses for schema verification. No tokens.
set -eu
command -v curl >/dev/null 2>&1 || { echo 'curl is required' >&2; exit 1; }
command -v tar >/dev/null 2>&1 || { echo 'tar is required' >&2; exit 1; }
base=https://stockping.meowvps.com
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
stamp=$(date -u +%Y%m%dT%H%M%SZ)
output="$PWD/stockping-samples-$stamp.tar.gz"
manifest="$work/manifest.txt"
printf 'Collected UTC: %s\nPublic endpoints; no credentials.\n' "$stamp" > "$manifest"
fetch() {
  name=$1
  path=$2
  timeout=$3
  printf '\n--- %s ---\nURL: %s%s\n' "$name" "$base" "$path" >> "$manifest"
  echo "Fetching $name..."
  rc=0
  curl -sS --proto '=https' --connect-timeout 8 --max-time "$timeout" \
    --max-filesize 20971520 -A 'VPS-Radar-schema-probe/0.1' \
    -o "$work/$name.body" \
    -w 'HTTP %{http_code}\nContent-Type: %{content_type}\nBytes: %{size_download}\n' \
    "$base$path" >> "$manifest" 2> "$work/$name.error" || rc=$?
  printf 'curl exit: %s\n' "$rc" >> "$manifest"
  if [ ! -s "$work/$name.error" ]; then rm -f "$work/$name.error"; fi
}
fetch documentation / 15
fetch merchants /v1/merchants 20
fetch products /v1/products 40
fetch dmit_products '/v1/products?merchant=dmit' 20
fetch events '/v1/events?since=0' 20
# A short capture may end with curl exit 28; this is normal for a persistent stream.
fetch stream /v1/stream 12
tar -czf "$output" -C "$work" .
cat "$manifest"
printf '\nUpload this archive for review: %s\n' "$output"
