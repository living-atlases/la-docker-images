#!/bin/bash
# Unit test for check-java-cve.sh with a stub docker: each fake image is a
# directory with the probe's output, so no image is pulled.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
C=$REPO_ROOT/scripts/check-java-cve.sh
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
# image NAME VERSION OPTS: what the probe would print for that image.
image() {
  { [ -n "$2" ] && printf 'version %s\nhome /opt/java/openjdk\n' "$2"; echo "opts $3"; } > "$W/img/${1//\//_}"
}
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

image la/collectory 17.0.20.1 ""
expect la/collectory 1 "vulnerable to CVE-2026-114938 (< 17.0.21.1)"
image la/collectory-mit 17.0.20.1 "-XX:-UseBASE64Intrinsics  "
expect la/collectory-mit 0 "mitigated"
# The last one wins, as in the JVM: _JAVA_OPTIONS turns it back on.
image la/undone 17.0.20.1 "-XX:-UseBASE64Intrinsics  -XX:+UseBASE64Intrinsics"
expect la/undone 1 "vulnerable"
image la/avx 21.0.13 "-XX:UseAVX=2  "
expect la/avx 0 "mitigated"
image la/avx3 21.0.13 "-XX:UseAVX=3  "
expect la/avx3 1 "< 21.0.13.1"
image la/patched 17.0.21.1 ""
expect la/patched 0 "patched"
image la/patched21 21.0.13.1 ""
expect la/patched21 0 "patched"
image la/es 22.0.2 ""
expect la/es 1 "line 22 has no fixed release"
image la/old17 17.0.5 ""
expect la/old17 0 "not affected"
image la/j11 11.0.33 ""
expect la/j11 0 "not affected"
image la/j8 1.8.0_504 ""
expect la/j8 0 "not affected"
image la/nginx "" ""
expect la/nginx 0 "not a Java image"
expect la/missing 2 "could not start sh"

if [ "$failures" -gt 0 ]; then echo "$failures failure(s)"; exit 1; fi
echo "check-java-cve OK"
