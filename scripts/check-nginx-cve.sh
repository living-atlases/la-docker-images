#!/bin/bash
# Fails when an image ships an nginx vulnerable to the HTTP/2 and HTTP/3 RCEs of
# 2026-11-19: CVE-2026-123633 (use-after-free in ngx_http_v2_module),
# CVE-2026-123007 (integer underflow in HTTP/2 flow control, heap overflow) and
# CVE-2026-121810 (use-after-free in ngx_http_v3_module). Fixed upstream in
# 1.30.7 (stable) and 1.31.9 (mainline); older lines (1.28, 1.29...) have no
# fixed release.
#
# The version is the one `nginx -v` reports, compared upstream: this gate is for
# images built on the nginx.org bases (nginx, nginx-unprivileged), whose version
# is the upstream one. An image with nginx from Debian or Ubuntu packages reports
# the upstream base of a patched package too, so it fails here until rebuilt on
# an nginx.org base or until NGINX_CVE_MIN_VERSIONS says otherwise.
#
# The gate does not read the image's config: a vulnerable nginx fails even with
# HTTP/2 off, because the compose file or a mounted conf.d can turn it on.
#
# Usage: ./scripts/check-nginx-cve.sh <image>
#   NGINX_CVE_MIN_VERSIONS overrides the fixed releases per X.Y line.
# Exit: 0 no nginx or patched; 1 vulnerable; 2 could not tell.
set -u

IMAGE=${1:?usage: $0 <image>}
MINS=${NGINX_CVE_MIN_VERSIONS:-1.30=1.30.7,1.31=1.31.9}

PROBE='command -v nginx >/dev/null 2>&1 || { echo "none"; exit 0; }; nginx -v 2>&1'

if ! out=$(docker run --rm --entrypoint sh "$IMAGE" -c "$PROBE" 2>/dev/null); then
  echo "❓ $IMAGE: could not start sh in the image to read its nginx"
  exit 2
fi
if [ "$out" = none ]; then
  echo "ℹ️  $IMAGE: no nginx in the image"
  exit 0
fi
version=$(sed -n 's/.*nginx\/\([0-9][0-9.]*\).*/\1/p' <<< "$out" | head -1)
if [ -z "$version" ]; then
  echo "❓ $IMAGE: nginx -v gave no version ($out)"
  exit 2
fi

line=$(cut -d. -f1,2 <<< "$version")
newer=1
for pair in ${MINS//,/ }; do
  if [ "${pair%%=*}" = "$line" ]; then
    if dpkg --compare-versions "$version" ge "${pair#*=}"; then
      echo "✅ $IMAGE: nginx $version >= ${pair#*=}, patched for CVE-2026-123633/123007"
      exit 0
    fi
    echo "❌ $IMAGE: nginx $version is vulnerable to CVE-2026-123633/123007 (< ${pair#*=})"
    echo "   rebuild on nginx >= ${pair#*=}"
    exit 1
  fi
  dpkg --compare-versions "$version" gt "${pair#*=}" || newer=0
done
if [ "$newer" = 1 ]; then
  echo "✅ $IMAGE: nginx $version is newer than every fixed line"
  exit 0
fi
echo "❌ $IMAGE: nginx $version is vulnerable to CVE-2026-123633/123007 (line $line has no fixed release)"
echo "   rebuild on nginx 1.30.7+ (stable) or 1.31.9+ (mainline)"
exit 1
