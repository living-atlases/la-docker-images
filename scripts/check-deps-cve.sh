#!/bin/bash
# Fails when an image ships a LIBRARY (a jar inside the war, the npm tree in a
# bundle) with a CVE that is exploited in the wild or critical, and that has a
# fix available.
#
# Why here and not in the fleet's monitoring: the weekly image scan on the
# docker hosts finds these too, but days after the image is already published
# and running. This is the same question asked where it can still stop a
# release. `test-security-upgrade.sh` is next to it and asks another one: it
# looks at the OS packages of the base, which this gate skips on purpose.
#
# Why the IMAGE and not the manifests: the images are assembled from artifacts
# published on Nexus (see artifact_resolver.py), so a pom.xml in build/temp_* is
# not what ships. And measured on 2026-11-29, osv-scanner reads pom.xml but NOT
# build.gradle, and package.json only through its lockfile, so a manifest scan
# would have skipped the Grails side without saying so. Scanning the image gets
# what really ships, whatever built it: 43 Maven packages inside one war.
#
# osv-scanner runs in its own pinned container (OSV_SCANNER_IMAGE) and needs
# network: it asks api.osv.dev. No network means no answer, and no answer is
# reported as "could not tell" (2), never as a clean image.
#
# Usage: ./scripts/check-deps-cve.sh <image> [--archive <tar>]
#   OSV_SCANNER_IMAGE   scanner image, pinned by digest
#   DEPS_CVE_ACCEPTED   accept file (default deps-cve-accepted.json)
#   DEPS_CVE_KEV_CACHE  where the CISA catalogue is cached
#   DEPS_CVE_SKIP_KEV=1 run without the catalogue (then KEV cannot be told,
#                       and the gate says so)
# Exit: 0 nothing blocking, 1 something blocking, 2 could not tell.
set -u

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE=${1:?usage: $0 <image> [--archive <tar>]}
ARCHIVE=""
[ "${2:-}" = "--archive" ] && ARCHIVE=${3:?usage: $0 <image> --archive <tar>}

# v2.7.1, released 2026-11-09. Pinned by digest, as everything else here is:
# a tag can move under us and a different scanner is a different verdict.
OSV_SCANNER_IMAGE=${OSV_SCANNER_IMAGE:-ghcr.io/google/osv-scanner@sha256:a70ffffc2bfd33482953e5d6b64c6fcdb30239717a07b0f0d3ab2859ce3e4cde}
ACCEPTED=${DEPS_CVE_ACCEPTED:-$REPO_ROOT/deps-cve-accepted.json}
KEV_URL=${DEPS_CVE_KEV_URL:-https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json}
KEV_CACHE=${DEPS_CVE_KEV_CACHE:-${TMPDIR:-/tmp}/cisa-kev.json}
KEV_MAX_AGE_H=${DEPS_CVE_KEV_MAX_AGE_H:-24}
KEV_STALE_H=${DEPS_CVE_KEV_STALE_H:-168}

W=$(mktemp -d) || exit 2
trap 'rm -rf "$W"' EXIT

# --- the image, as a tar the scanner can read -------------------------------
if [ -z "$ARCHIVE" ]; then
  ARCHIVE=$W/image.tar
  if ! docker save "$IMAGE" -o "$ARCHIVE" 2>"$W/save.err"; then
    echo "❓ $IMAGE: docker save failed: $(tr -d '\n' < "$W/save.err" | cut -c1-200)"
    exit 2
  fi
fi
[ -s "$ARCHIVE" ] || { echo "❓ $IMAGE: $ARCHIVE is empty"; exit 2; }

# --- the CISA KEV catalogue -------------------------------------------------
# A KEV is what fails the build whatever its severity, so a missing catalogue is
# not "no KEV": it is not knowing. The cache keeps a build from downloading it
# once per image.
KEV_ARG=()
if [ "${DEPS_CVE_SKIP_KEV:-0}" = 1 ]; then
  echo "⚠️  $IMAGE: running without the CISA catalogue, so KEV cannot be told"
else
  edad=99999
  if [ -s "$KEV_CACHE" ]; then
    edad=$(( ( $(date +%s) - $(stat -c %Y "$KEV_CACHE") ) / 3600 ))
  fi
  if [ "$edad" -ge "$KEV_MAX_AGE_H" ]; then
    if curl -sSf --max-time 120 -o "$W/kev.json" "$KEV_URL" 2>"$W/curl.err" &&
       python3 -c 'import json,sys; json.load(open(sys.argv[1]))["vulnerabilities"]' "$W/kev.json"; then
      mv "$W/kev.json" "$KEV_CACHE"
      edad=0
    elif [ "$edad" -le "$KEV_STALE_H" ]; then
      # One flaky download is no reason to stop a build: with yesterday's
      # catalogue a KEV is told just as well, and the age is printed.
      echo "⚠️  $IMAGE: could not refresh the CISA catalogue, using the cached one"\
           "from ${edad}h ago: $(tr -d '\n' < "$W/curl.err" | cut -c1-120)"
    else
      echo "❓ $IMAGE: no usable CISA KEV catalogue (download failed and the cache"\
           "is ${edad}h old): KEV cannot be told"
      exit 2
    fi
  fi
  KEV_ARG=(--kev "$KEV_CACHE")
fi

# --- the scan ---------------------------------------------------------------
# Read-only mount: the scanner never needs to write in the tar, and it warns
# itself that its enrichers are risky on untrusted artifacts.
docker run --rm -v "$ARCHIVE:/scan/image.tar:ro" "$OSV_SCANNER_IMAGE" \
  scan image --archive /scan/image.tar --format json > "$W/osv.json" 2>"$W/osv.err"
rc=$?
# 0 = nothing found, 1 = findings. Anything else (127 without network) means it
# did not run, and an empty report would read as a clean image.
if [ "$rc" != 0 ] && [ "$rc" != 1 ]; then
  echo "❓ $IMAGE: osv-scanner exited $rc, so nothing was scanned:"\
       "$(grep -m1 -i error "$W/osv.err" | cut -c1-220)"
  exit 2
fi

ACC_ARG=()
[ -s "$ACCEPTED" ] && ACC_ARG=(--accepted "$ACCEPTED")
python3 "$REPO_ROOT/scripts/deps_cve_verdict.py" --osv "$W/osv.json" --image "$IMAGE" \
  "${KEV_ARG[@]}" "${ACC_ARG[@]}"
