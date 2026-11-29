#!/bin/bash
# Exit 0 when an image CMD (docker inspect '{{json .Config.Cmd}}') is only a bare
# shell, e.g. ["/bin/bash"]: a tool or batch image (la-pipelines) that starts no
# service, so there is no JVM whose JAVA_OPTS the runtime could override.
# Usage: is-shell-cmd.sh '<json cmd>'
[[ ${1:-} =~ ^\[\"(/usr)?(/bin/)?(ba|da|z)?sh\"\]$ ]]
