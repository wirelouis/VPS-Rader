#!/bin/sh
# Bounded public, read-only sample capture. No account, credentials, or order submission.
set -eu
command -v curl >/dev/null 2>&1 || { echo 'curl is required' >&2; exit 1; }
command -v tar >/dev/null 2>&1 || { echo 'tar is required' >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT HUP INT TERM
stamp=$(date -u +%Y%m%dT%H%M%SZ)
output="$PWD/radar-samples-$stamp.tar.gz"
manifest="$work/manifest.txt"
printf 'Collected UTC: %s\nPublic endpoints only; no credentials.\n' "$stamp" > "$manifest"
fetch() {
  name=$1; url=$2; timeout=$3
  printf '\n--- %s ---\nURL: %s\n' "$name" "$url" >> "$manifest"
  echo "Fetching $name..."
  rc=0
  curl -sS --proto '=https' --proto-redir '=https' --location --max-redirs 3 --connect-timeout 8 --max-time "$timeout" --max-filesize 25165824 \
    -A 'VPS-Radar-schema-probe/0.2' -o "$work/$name.body" \
    -w 'HTTP %{http_code}\nContent-Type: %{content_type}\nBytes: %{size_download}\nFinal URL: %{url_effective}\n' "$url" >> "$manifest" 2> "$work/$name.error" || rc=$?
  printf 'curl exit: %s\n' "$rc" >> "$manifest"
  if [ ! -s "$work/$name.error" ]; then rm -f "$work/$name.error"; fi
}
fetch ppflight 'https://www.ppflight.com/api/public/v1/stock' 25
for src in stockping kunai; do
  if [ "$src" = stockping ]; then base='https://stockping.meowvps.com/v1'; else base='https://ai.ikunl.net/v1'; fi
  fetch "$src-merchants" "$base/merchants" 20
  fetch "$src-products" "$base/products" 40
  fetch "$src-events" "$base/events?since=0&limit=10" 20
  fetch "$src-stream" "$base/stream" 12
done
fetch vmrack-pricing 'https://www.vmrack.net/zh-CN/pricing' 25
# Known public product configuration pages; GET only, no cookies or checkout.
fetch dmit-known-pid 'https://www.dmit.io/cart.php?a=add&pid=186' 20
fetch bwh-known-pid 'https://bandwagonhost.com/cart.php?a=add&pid=158' 20
tar -czf "$output" -C "$work" .
cat "$manifest"
printf '\nReview and upload this archive for schema validation: %s\n' "$output"
