#!/usr/bin/env bash
# Pull images for the container-backed tests, retrying when the registry fails:
# one 502 from Docker Hub should not fail a whole test run.
# Usage: scripts/ci-pull-images.sh IMAGE...
set -euo pipefail
for image in "$@"; do
  for attempt in 1 2 3 4 5; do
    docker pull --quiet "$image" && break
    [ "$attempt" -lt 5 ] || { echo "::error::could not pull $image"; exit 1; }
    sleep $((attempt * 10))
  done
done
