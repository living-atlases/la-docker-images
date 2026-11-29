#!/bin/bash
# Unit test for the library CVE gate. Stdlib only and no network: it runs in the
# Validate Sync stage, before the venv exists.
#
# The report in scripts/fixtures/osv-image-biocache.json is a REAL osv-scanner
# v2.7.1 run against a published image (livingatlases/biocache-service:3.9.0),
# trimmed to four packages. Hand-written shapes would have missed what this
# fixture pins down: `max_severity` is a string that can be empty, the rating
# then lives in database_specific.severity, the fixed version is an event inside
# affected[].ranges, and one finding carries 18 aliases.
#
# What matters here:
#   - a KEV fails whatever its severity (the jetty one scores 6.9, and a
#     severity threshold alone would wave it through);
#   - OS packages are skipped: that is test-security-upgrade.sh's question, and
#     judging them here would flood the gate;
#   - nothing is excused by silence: an accept entry needs a reason and an
#     expiry date, and an expired one fails again;
#   - a scan that did not work is 2, never 0. A clean image and a broken scan
#     look identical otherwise, and that silent pass is the whole point.
set -u
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
V=$REPO_ROOT/scripts/deps_cve_verdict.py
FIX=$REPO_ROOT/scripts/fixtures/osv-image-biocache.json
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
failures=0
IMG=livingatlases/biocache-service:3.9.0
TODAY=2026-11-29

# A tiny CISA catalogue: just the CVE the fixture's jetty finding carries.
printf '{"vulnerabilities": [{"cveID": "CVE-2023-44487"}]}\n' > "$W/kev.json"
printf '{"vulnerabilities": [{"cveID": "CVE-1999-0001"}]}\n' > "$W/kev-empty.json"

# expect WHAT RC PATTERN -- extra args go to the verdict script.
expect() {
  local what=$1 want=$2 pat=$3; shift 3
  local out rc
  set +e; out=$(python3 "$V" --osv "$FIX" --image "$IMG" --today "$TODAY" "$@" 2>&1); rc=$?; set -e
  if [ "$rc" = "$want" ] && [[ $out == *"$pat"* ]]; then
    echo "✅ PASS: $what -> $rc"
  else
    echo "❌ FAIL: $what: expected $want '$pat', got $rc"
    printf '%s\n' "$out" | sed 's/^/        /'
    failures=$((failures + 1))
  fi
}

# --- what fails, and why ----------------------------------------------------
# Two criticals with a fix, no catalogue: KEV cannot be told, so the jetty one
# is not blocking yet and the two criticals are.
expect "two criticals with a fix" 1 "2 blocking"
expect "critical names its fix" 1 "org.pac4j:pac4j-jwt 5.7.1 -> 6.3.3"
# The same report with the catalogue: the KEV joins them, and it scores 6.9, so
# only the catalogue could have caught it.
expect "a KEV fails whatever its severity" 1 "3 blocking" --kev "$W/kev.json"
expect "the KEV says why" 1 "CVE-2023-44487" --kev "$W/kev.json"
expect "a catalogue without it does not invent one" 1 "2 blocking" --kev "$W/kev-empty.json"
# The OS package of the fixture (coreutils) is never judged here.
expect "OS findings are skipped" 1 "1 OS findings skipped" --kev "$W/kev.json"
expect "no OS package in the verdict" 1 "blocking" --kev "$W/kev.json"
if python3 "$V" --osv "$FIX" --image "$IMG" --today "$TODAY" --kev "$W/kev.json" 2>&1 |
   grep -q coreutils; then
  echo "❌ FAIL: an OS package reached the verdict"; failures=$((failures + 1))
else
  echo "✅ PASS: no OS package in the verdict"
fi

# --- no fix, and no readable severity ---------------------------------------
# Without a fix there is nothing a rebuild can do, so it is counted and does not
# fail. And when osv-scanner leaves max_severity empty -- it does, for some
# advisories -- the rating has to come from database_specific.severity, or a
# CRITICAL walks through in silence.
python3 - "$W/nofix.json" "$FIX" <<'EOP'
import json, sys
d = json.load(open(sys.argv[2]))
for r in d["results"]:
    for p in r["packages"]:
        for v in p.get("vulnerabilities", []):
            for a in v.get("affected", []):
                for rg in a.get("ranges", []):
                    rg["events"] = [e for e in rg["events"] if not e.get("fixed")]
json.dump(d, open(sys.argv[1], "w"))
EOP
set +e
out=$(python3 "$V" --osv "$W/nofix.json" --image "$IMG" --today "$TODAY" --kev "$W/kev.json" 2>&1); rc=$?
set -e
if [ "$rc" = 0 ] && [[ $out == *"3 without a fix"* ]]; then
  echo "✅ PASS: nothing to install, nothing to fail -> 0"
else
  echo "❌ FAIL: no-fix findings: expected 0 and '3 without a fix', got $rc '$out'"
  failures=$((failures + 1))
fi
python3 - "$W/nosev.json" "$FIX" <<'EOP'
import json, sys
d = json.load(open(sys.argv[2]))
for r in d["results"]:
    for p in r["packages"]:
        if ":" in (p["package"].get("ecosystem") or ""):
            continue
        for g in p["groups"]:
            g["max_severity"] = ""          # as osv-scanner leaves it sometimes
        for v in p.get("vulnerabilities", []):
            v.setdefault("database_specific", {})["severity"] = "CRITICAL"
json.dump(d, open(sys.argv[1], "w"))
EOP
set +e
out=$(python3 "$V" --osv "$W/nosev.json" --image "$IMG" --today "$TODAY" 2>&1); rc=$?
set -e
if [ "$rc" = 1 ] && [[ $out == *"critical (CRITICAL)"* ]]; then
  echo "✅ PASS: an empty score falls back to the GitHub rating -> 1"
else
  echo "❌ FAIL: empty score: expected 1 and 'critical (CRITICAL)', got $rc '$out'"
  failures=$((failures + 1))
fi

# --- the accept file --------------------------------------------------------
acc() { printf '{"accepted": [%s]}\n' "$1" > "$W/acc.json"; }
UNO='{"image": "livingatlases/biocache-service", "id": "CVE-2026-29000",
      "reason": "upstream pac4j 6 needs the cas migration", "expires": "2026-12-31"}'
acc "$UNO"
expect "an accepted one stops blocking" 1 "1 blocking, 1 accepted" --accepted "$W/acc.json"
acc "${UNO/2026-12-31/2026-11-28}"
expect "an expired acceptance fails again" 1 "acceptance expired on 2026-11-28" --accepted "$W/acc.json"
acc '{"image": "*", "id": "CVE-2026-29000", "reason": "x", "expires": "2026-12-31"}'
expect "image * matches" 1 "1 accepted" --accepted "$W/acc.json"
acc '{"image": "another/image", "id": "CVE-2026-29000", "reason": "x", "expires": "2026-12-31"}'
expect "another image does not" 1 "0 accepted" --accepted "$W/acc.json"
# An entry without a reason or without a date is an oversight, not an
# acceptance: it has to be loud, or the gate gets emptied one silent line at a
# time.
acc '{"image": "*", "id": "CVE-2026-29000", "expires": "2026-12-31"}'
expect "no reason, no acceptance" 2 "missing 'reason'" --accepted "$W/acc.json"
acc '{"image": "*", "id": "CVE-2026-29000", "reason": "x"}'
expect "no expiry, no acceptance" 2 "missing 'expires'" --accepted "$W/acc.json"
acc '{"image": "*", "id": "CVE-2026-29000", "reason": "x", "expires": "soon"}'
expect "a bad date is loud" 2 "bad expires" --accepted "$W/acc.json"
printf 'not json\n' > "$W/acc.json"
expect "a broken accept file is loud" 2 "is broken" --accepted "$W/acc.json"

# --- could not tell is never OK ---------------------------------------------
set +e
out=$(python3 "$V" --osv "$W/missing.json" --image "$IMG" 2>&1); rc=$?
set -e
if [ "$rc" = 2 ] && [[ $out == *"no readable osv-scanner report"* ]]; then
  echo "✅ PASS: no report -> 2"
else
  echo "❌ FAIL: no report: expected 2, got $rc '$out'"; failures=$((failures + 1))
fi
# This is what the scanner leaves behind when it has no network: it exits 127
# and writes nothing. An empty report must not read as a clean image.
: > "$W/empty.json"
set +e
out=$(python3 "$V" --osv "$W/empty.json" --image "$IMG" 2>&1); rc=$?
set -e
if [ "$rc" = 2 ]; then echo "✅ PASS: empty report -> 2"
else echo "❌ FAIL: empty report: expected 2, got $rc '$out'"; failures=$((failures + 1)); fi
printf '{"results": []}\n' > "$W/noresults.json"
set +e
out=$(python3 "$V" --osv "$W/noresults.json" --image "$IMG" 2>&1); rc=$?
set -e
if [ "$rc" = 2 ] && [[ $out == *"no results at all"* ]]; then
  echo "✅ PASS: a report with no results -> 2"
else
  echo "❌ FAIL: no results: expected 2, got $rc '$out'"; failures=$((failures + 1))
fi
# A missing catalogue is not "no KEV": it is not knowing.
set +e
out=$(python3 "$V" --osv "$FIX" --image "$IMG" --kev "$W/gone.json" 2>&1); rc=$?
set -e
if [ "$rc" = 2 ] && [[ $out == *"KEV cannot be told"* ]]; then
  echo "✅ PASS: missing catalogue -> 2"
else
  echo "❌ FAIL: missing catalogue: expected 2, got $rc '$out'"; failures=$((failures + 1))
fi

# --- an image with no libraries is not a failure ----------------------------
# Most images here are not Java (nginx, certs): judging them would be noise.
python3 - "$W/os-only.json" "$FIX" <<'PY'
import json, sys
d = json.load(open(sys.argv[2]))
for r in d["results"]:
    r["packages"] = [p for p in r["packages"]
                     if ":" in (p["package"].get("ecosystem") or "")]
d["results"] = [r for r in d["results"] if r["packages"]]
json.dump(d, open(sys.argv[1], "w"))
PY
set +e
out=$(python3 "$V" --osv "$W/os-only.json" --image "$IMG" --today "$TODAY" 2>&1); rc=$?
set -e
if [ "$rc" = 0 ] && [[ $out == *"no library packages found"* ]]; then
  echo "✅ PASS: an image with only OS packages -> 0"
else
  echo "❌ FAIL: OS-only image: expected 0, got $rc '$out'"; failures=$((failures + 1))
fi

# A Java image whose libraries are clean must NOT print the same line as one
# whose jars the extractor missed: the packages are counted apart from the
# findings, so the suspicious case (library packages = 0) stays visible.
python3 - "$W/clean.json" "$FIX" <<'EOP'
import json, sys
d = json.load(open(sys.argv[2]))
for r in d["results"]:
    for p in r["packages"]:
        p["groups"] = []
        p["vulnerabilities"] = []
json.dump(d, open(sys.argv[1], "w"))
EOP
set +e
out=$(python3 "$V" --osv "$W/clean.json" --image "$IMG" --today "$TODAY" 2>&1); rc=$?
set -e
if [ "$rc" = 0 ] && [[ $out == *"3 library packages"* ]] && [[ $out != *"no library packages"* ]]; then
  echo "✅ PASS: a clean Java image counts its packages -> 0"
else
  echo "❌ FAIL: clean image: expected 0 and '3 library packages', got $rc '$out'"
  failures=$((failures + 1))
fi

# --- the wrapper's own contract ---------------------------------------------
# No shell syntax error, and the scanner image pinned by digest: a tag can move
# under us, and a different scanner is a different verdict.
bash -n "$REPO_ROOT/scripts/check-deps-cve.sh" ||
  { echo "❌ FAIL: check-deps-cve.sh does not parse"; failures=$((failures + 1)); }
if grep -q 'ghcr.io/google/osv-scanner@sha256:' "$REPO_ROOT/scripts/check-deps-cve.sh"; then
  echo "✅ PASS: the scanner is pinned by digest"
else
  echo "❌ FAIL: the scanner is not pinned by digest"; failures=$((failures + 1))
fi
# A docker save that fails, or a scanner that exits anything but 0/1, has to be
# 2: that is the path a build without network takes.
for pat in 'docker save failed' 'osv-scanner exited'; do
  grep -q "$pat" "$REPO_ROOT/scripts/check-deps-cve.sh" ||
    { echo "❌ FAIL: the wrapper does not report '$pat'"; failures=$((failures + 1)); }
done

if [ "$failures" = 0 ]; then
  echo "✅ check-deps-cve: all checks passed"
else
  echo "❌ check-deps-cve: $failures check(s) failed"
fi
exit $(( failures > 0 ))
