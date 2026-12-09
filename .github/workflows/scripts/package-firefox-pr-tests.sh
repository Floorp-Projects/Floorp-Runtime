#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
set -euo pipefail

objdir="$PWD/obj-x86_64-pc-linux-gnu"
output="${RUNNER_TEMP:?RUNNER_TEMP is required}"
staging=$(mktemp -d "$output/firefox-pr-tests.XXXXXX")
trap 'rm -rf -- "$staging"' EXIT

# Stage the inputs used by these archives without invoking the unrelated
# jsreftest and C++ test targets. Run staging together so it is done only once.
make -C "$objdir" -j1 -s stage-config stage-mach stage-extensions
for kind in common mochitest condprof; do
  ./mach python -m mozbuild.action.test_archive "$kind" "$staging/$kind.tests.tar.zst"
done

git rev-parse HEAD > "$staging/runtime-revision.txt"
printf '%s/%s/actions/runs/%s\n' "${GITHUB_SERVER_URL}" "${GITHUB_REPOSITORY}" "${GITHUB_RUN_ID}" > "$staging/daily-run.txt"
tar -cf "$output/firefox-pr-tests-linux-x86_64.tar" -C "$staging" \
  runtime-revision.txt daily-run.txt common.tests.tar.zst mochitest.tests.tar.zst condprof.tests.tar.zst
