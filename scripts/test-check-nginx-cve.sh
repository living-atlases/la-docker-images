#!/bin/bash
# Unit test for check-nginx-cve.sh with a stub docker: each fake image is a
# file with the probe's output, so no image is pulled.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
C=$REPO_ROOT/scripts/check-nginx-cve.sh
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
command -v dpkg >/dev/null || { echo "SKIP: no dpkg"; exit 0; }
mkdir -p "$W/bin" "$W/img"
cat > "$W/bin/docker" <<EOF
#!/bin/bash
# docker run --rm --entrypoint sh <image> -c <probe>
img=\$5; f="$W/img/\${img//\//_}"
[ -f "\$f" ] || exit 125
cat "\$f"
EOF
chmod +x "$W/bin/docker"
failures=0
# image NAME OUTPUT: what the probe would print for that image.
image() { printf '%s\n' "$2" > "$W/img/${1//\//_}"; }
# expect NAME RC PATTERN
expect() {
  local out rc
  set +e; out=$(PATH="$W/bin:$PATH" bash "$C" "$1"); rc=$?; set -e
  if [ "$rc" = "$2" ] && [[ $out == *"$3"* ]]; then
    echo "✅ PASS: $1 -> $rc"
  else
    echo "❌ FAIL: $1: expected $2 '$3', got $rc '$out'"; failures=$((failures + 1))
  fi
}

image la/sds-static-home "nginx version: nginx/1.30.6"
expect la/sds-static-home 1 "vulnerable to CVE-2026-123633/123007 (< 1.30.7)"
image la/patched "nginx version: nginx/1.30.7"
expect la/patched 0 "patched"
image la/mainline-old "nginx version: nginx/1.31.8"
expect la/mainline-old 1 "< 1.31.9"
image la/mainline "nginx version: nginx/1.31.9"
expect la/mainline 0 "patched"
image la/old "nginx version: nginx/1.28.0"
expect la/old 1 "line 1.28 has no fixed release"
image la/ubuntu "nginx version: nginx/1.24.0 (Ubuntu)"
expect la/ubuntu 1 "line 1.24 has no fixed release"
image la/future "nginx version: nginx/1.32.1"
expect la/future 0 "newer than every fixed line"
image la/collectory "none"
expect la/collectory 0 "no nginx"
image la/odd "nginx: something else"
expect la/odd 2 "gave no version"
expect la/missing 2 "could not start sh"

if [ "$failures" -gt 0 ]; then echo "$failures failure(s)"; exit 1; fi
echo "check-nginx-cve OK"
