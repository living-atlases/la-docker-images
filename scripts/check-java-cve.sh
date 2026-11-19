#!/bin/bash
# Fails when an image ships a JDK vulnerable to Java4Shell (CVE-2026-114938)
# with nothing in its environment that mitigates it.
#
# Java4Shell is a heap overflow in HotSpot's AVX-512 Base64 decoder: an
# unauthenticated RCE on JDK 17.0.6+ and on every line from 18 to 27 that has
# not been patched, on any x86-64 CPU with AVX-512 VBMI (most current Xeon and
# Zen 4+ servers). Fixed upstream on 2026-11-17: 17.0.21.1, 21.0.13.1,
# 25.0.5.1, 27.0.1.1. Lines without a fixed release (18-20, 22-24, 26) fail
# unless mitigated.
#
# Mitigated means JAVA_TOOL_OPTIONS, JDK_JAVA_OPTIONS or _JAVA_OPTIONS in the
# image carry -XX:-UseBASE64Intrinsics or -XX:UseAVX=0..2, the last one
# winning, in the order the JVM reads them. JAVA_OPTS does not count: only the
# start scripts read it, and a compose file can replace it.
#
# The JDK is found by its `release` file under $JAVA_HOME, /opt/java/openjdk,
# /usr/lib/jvm/* or /usr/share/*/jdk (Elasticsearch bundles its own), so images
# whose JDK does not come from the Temurin base are caught too.
#
# Usage: ./scripts/check-java-cve.sh <image>
#   JAVA_CVE_MIN_VERSIONS overrides the fixed releases per feature line.
# Exit: 0 not affected, patched or mitigated; 1 vulnerable; 2 could not tell.
set -u

IMAGE=${1:?usage: $0 <image>}
MINS=${JAVA_CVE_MIN_VERSIONS:-17=17.0.21.1,21=21.0.13.1,25=25.0.5.1,27=27.0.1.1}

# shellcheck disable=SC2016
PROBE='
for h in "${JAVA_HOME:-}" /opt/java/openjdk /usr/lib/jvm/* /usr/share/*/jdk; do
  [ -n "$h" ] && [ -r "$h/release" ] || continue
  sed -n "s/^JAVA_VERSION=\"\{0,1\}\([^\"]*\)\"\{0,1\}$/version \1/p" "$h/release"
  echo "home $h"
  break
done
echo "opts ${JAVA_TOOL_OPTIONS:-} ${JDK_JAVA_OPTIONS:-} ${_JAVA_OPTIONS:-}"
'

if ! out=$(docker run --rm --entrypoint sh "$IMAGE" -c "$PROBE" 2>/dev/null); then
  echo "❓ $IMAGE: could not start sh in the image to read its JDK"
  exit 2
fi
version=$(sed -n 's/^version //p' <<< "$out" | head -1)
home=$(sed -n 's/^home //p' <<< "$out" | head -1)
opts=$(sed -n 's/^opts //p' <<< "$out" | head -1)

if [ -z "$version" ]; then
  echo "ℹ️  $IMAGE: no JDK release file found, not a Java image"
  exit 0
fi

feature=${version#1.}
feature=${feature%%[._+-]*}
if ! [[ $feature =~ ^[0-9]+$ ]] || [ "$feature" -lt 17 ] || [ "$feature" -gt 27 ] ||
   { [ "$feature" = 17 ] && dpkg --compare-versions "$version" lt 17.0.6; }; then
  echo "✅ $IMAGE: JDK $version not affected by CVE-2026-114938"
  exit 0
fi

min=""
for pair in ${MINS//,/ }; do
  [ "${pair%%=*}" = "$feature" ] && min=${pair#*=}
done
if [ -n "$min" ] && dpkg --compare-versions "$version" ge "$min"; then
  echo "✅ $IMAGE: JDK $version >= $min, patched for CVE-2026-114938"
  exit 0
fi

b64=""; avx=""
for t in $opts; do
  case "$t" in
    -XX:-UseBASE64Intrinsics) b64=- ;;
    -XX:+UseBASE64Intrinsics) b64=+ ;;
    -XX:UseAVX=*) avx=${t#*=} ;;
  esac
done
why=${min:+"< $min"}; why=${why:-"line $feature has no fixed release"}
if [ "$b64" = - ] || { [[ $avx =~ ^[0-9]+$ ]] && [ "$avx" -le 2 ]; }; then
  echo "⚠️  $IMAGE: JDK $version ($why) mitigated in its environment, rebuild once the base is patched"
  exit 0
fi
echo "❌ $IMAGE: JDK $version in $home is vulnerable to CVE-2026-114938 ($why)"
echo "   rebuild on a patched base, or set JAVA_TOOL_OPTIONS=-XX:-UseBASE64Intrinsics in the image"
exit 1
