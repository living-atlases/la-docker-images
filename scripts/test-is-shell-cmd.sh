#!/bin/bash
# Unit test for is-shell-cmd.sh: which image CMDs skip the JAVA_OPTS checks.
set -uo pipefail
C="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/is-shell-cmd.sh"
failures=0
expect() {  # expect RC CMD
  "$C" "$2"; local rc=$?
  if [ "$rc" = "$1" ]; then echo "✅ PASS: $2 -> $rc"; else echo "❌ FAIL: $2: expected $1, got $rc"; failures=$((failures + 1)); fi
}
expect 0 '["/bin/bash"]'
expect 0 '["/bin/sh"]'
expect 0 '["bash"]'
expect 0 '["/usr/bin/bash"]'
# Services: they start a JVM, so the checks stay.
expect 1 '["/bin/sh","-c","exec java ${JAVA_OPTS} -jar /opt/app.war"]'
expect 1 '["catalina.sh","run"]'
expect 1 '["/bin/bash","-c","java -jar x.jar"]'
expect 1 'null'
expect 1 ''
[ "$failures" = 0 ] || { echo "$failures failure(s)"; exit 1; }
