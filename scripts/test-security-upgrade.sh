#!/bin/bash
# Tests templates/scripts/security-upgrade.sh in real base images (needs docker):
# a vulnerable brotli must fail the check, and the full run must upgrade it.
# The vulnerable builds are installed from each release's own archive pocket,
# or pinned by digest where the distro keeps no old package (Alpine).
#
# Most cases need the network (the distro archive, the registry). A case whose
# setup or package fetch fails proves nothing either way, so it is neither a
# PASS nor a FAIL: it is retried, and if it still cannot run it is reported as
# inconclusive. Before this, a setup that failed on the network made the
# "is caught" cases PASS (any non-zero exit counted as caught) and the
# "is upgraded" cases fail the build (gh-14).
#
# Usage: ./scripts/test-security-upgrade.sh
# Exit:  0 all cases pass, 1 a case failed, 2 no failure but some case was
#        inconclusive (network or registry)
# Env:   SECURITY_UPGRADE_TEST_ATTEMPTS (3), SECURITY_UPGRADE_TEST_RETRY_DELAY (20 s),
#        SECURITY_UPGRADE_TEST_DOCKER_ARGS (extra docker run args; "--network none"
#        reproduces an outage)
set -u

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$REPO_ROOT/templates/scripts/security-upgrade.sh"
# nginx-unprivileged:stable-alpine of 2026-10-19, with brotli-libs 1.2.0-r1
OLD_ALPINE=nginxinc/nginx-unprivileged@sha256:f5116ed4606f3eb015dd4a8e28cb9b351476dc0ad4bc6e9f93b19cec130cdf03
ATTEMPTS=${SECURITY_UPGRADE_TEST_ATTEMPTS:-3}
RETRY_DELAY=${SECURITY_UPGRADE_TEST_RETRY_DELAY:-20}
read -r -a DOCKER_ARGS <<<"${SECURITY_UPGRADE_TEST_DOCKER_ARGS:-}"

# The exit a failed setup reports, so it is not taken for the script's verdict.
SETUP_FAILED=97
# The messages security-upgrade.sh prints when it rejects a brotli build.
VERDICT='security-upgrade: (libbrotli1|brotli-libs) .*(below the fixed|no known fixed build)'
# Output that means the network, not the code: apt and apk fetch errors, and
# security-upgrade.sh's own "update failed" (it hides apt's output).
NETWORK='Failed to fetch|Could not connect|Could not resolve|Temporary failure resolving|Unable to connect|Connection failed|connection timed out|network error|temporary error|DNS lookup error|DNS: transient error|stale/unavailable repositories|apt-get update failed'

failures=0
inconclusive=0

# One docker run of a case; sets out and rc.
run_once() {
  local image=$1 setup=$2
  shift 2
  # This harness retries a case itself, so the script's own retries stay off.
  out=$(docker run --rm "${DOCKER_ARGS[@]}" --user root -v "$SCRIPT:/security-upgrade.sh:ro" \
    -e SECURITY_UPGRADE_ATTEMPTS=1 \
    --entrypoint sh "$image" \
    -c "$setup true || exit $SETUP_FAILED; sh /security-upgrade.sh $*" 2>&1)
  rc=$?
}

# Classifies the last run: pass, fail or inconclusive.
verdict() {
  local expect=$1
  if [ "$expect" = pass ] && [ $rc -eq 0 ]; then echo pass; return; fi
  if [ "$expect" = fail ] && [ $rc -ne 0 ] && [ $rc -ne $SETUP_FAILED ] && [ $rc -ne 125 ] &&
    echo "$out" | grep -Eq "$VERDICT"; then
    echo pass; return
  fi
  # 125: docker itself failed (the image could not be pulled).
  if [ $rc -eq $SETUP_FAILED ] || [ $rc -eq 125 ] || echo "$out" | grep -Eq "$NETWORK"; then
    echo inconclusive; return
  fi
  echo fail
}

# case NAME EXPECT(pass|fail) IMAGE SETUP ARGS...
case_() {
  local name=$1 expect=$2 image=$3 setup=$4
  shift 4
  local out rc result attempt
  for ((attempt = 1; attempt <= ATTEMPTS; attempt++)); do
    run_once "$image" "$setup" "$@"
    result=$(verdict "$expect")
    [ "$result" = inconclusive ] || break
    [ $attempt -lt "$ATTEMPTS" ] && sleep "$RETRY_DELAY"
  done
  case $result in
    pass) echo "✅ PASS: $name: $(echo "$out" | tail -1)" ;;
    inconclusive)
      echo "⚠️  INCONCLUSIVE: $name (exit $rc after $ATTEMPTS attempts: network or registry, not the code)"
      echo "$out" | tail -3 | sed 's/^/     /'
      inconclusive=$((inconclusive + 1)) ;;
    *)
      echo "❌ FAIL: $name (exit $rc, expected $expect)"
      echo "$out" | tail -5 | sed 's/^/     /'
      failures=$((failures + 1)) ;;
  esac
}

# Cap apt's waits: an unreachable mirror otherwise costs minutes per case.
apt_timeout='echo "Acquire::http::Timeout \"15\"; Acquire::Retries \"1\";" > /etc/apt/apt.conf.d/99test-timeout &&'
jammy_old="$apt_timeout"' apt-get update -qq >/dev/null && DEBIAN_FRONTEND=noninteractive apt-get install -qq -y --allow-downgrades libbrotli1=1.0.9-2build6 >/dev/null &&'
bookworm_old="$apt_timeout"' apt-get update -qq >/dev/null && DEBIAN_FRONTEND=noninteractive apt-get install -qq -y --allow-downgrades libbrotli1=1.0.9-2+b6 >/dev/null &&'
focal_any="$apt_timeout"' apt-get update -qq >/dev/null && DEBIAN_FRONTEND=noninteractive apt-get install -qq -y libbrotli1 >/dev/null &&'

case_ "jammy 1.0.9-2build6 is caught" fail ubuntu:22.04 "$jammy_old" --check-only
case_ "jammy 1.0.9-2build6 is upgraded" pass ubuntu:22.04 "$jammy_old"
case_ "bookworm 1.0.9-2+b6 is caught" fail debian:bookworm-slim "$bookworm_old" --check-only
case_ "bookworm 1.0.9-2+b6 is upgraded" pass debian:bookworm-slim "$bookworm_old"
case_ "focal has no fixed build" fail ubuntu:20.04 "$focal_any"
case_ "alpine brotli-libs 1.2.0-r1 is caught" fail "$OLD_ALPINE" "" --check-only
case_ "alpine brotli-libs 1.2.0-r1 is upgraded" pass "$OLD_ALPINE" ""
case_ "no brotli installed is fine" pass debian:bookworm-slim "" --check-only

# An outage (no network at all, so it needs none): the script retries, then
# fails with the package manager's own error instead of hiding it (build #391).
out=$(docker run --rm --network none --user root -v "$SCRIPT:/security-upgrade.sh:ro" \
  -e SECURITY_UPGRADE_ATTEMPTS=2 -e SECURITY_UPGRADE_RETRY_DELAY=1 \
  --entrypoint sh debian:bookworm-slim -c \
  'echo "Acquire::http::Timeout \"5\";" > /etc/apt/apt.conf.d/99test-timeout; sh /security-upgrade.sh' 2>&1)
rc=$?
if [ $rc -eq 125 ]; then
  echo "⚠️  INCONCLUSIVE: an outage is retried and explained (docker could not run the image)"
  inconclusive=$((inconclusive + 1))
elif [ $rc -ne 0 ] &&
  echo "$out" | grep -q 'apt-get update failed (attempt 1 of 2), retrying' &&
  echo "$out" | grep -q 'apt-get update failed after 2 attempt(s):' &&
  echo "$out" | grep -Eq '^  .*(Failed to fetch|Temporary failure resolving|Could not resolve|Unable to connect)'; then
  echo "✅ PASS: an outage is retried and explained: $(echo "$out" | grep -E '^  ' | tail -1)"
else
  echo "❌ FAIL: an outage is retried and explained (exit $rc)"
  echo "$out" | tail -8 | sed 's/^/     /'
  failures=$((failures + 1))
fi

if [ $failures -ne 0 ]; then
  echo "❌ $failures security-upgrade case(s) failed, $inconclusive inconclusive"
  exit 1
fi
if [ $inconclusive -ne 0 ]; then
  echo "⚠️  $inconclusive security-upgrade case(s) inconclusive (network or registry): they prove nothing either way"
  exit 2
fi
echo "✅ security-upgrade.sh: all cases pass"
