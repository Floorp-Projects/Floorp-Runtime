# Validating an upstream Runtime candidate

A successful **Pull Upstream** run establishes source integration and required
patch compatibility. It does not establish that the resulting Runtime builds,
runs, is correctly signed, or is ready to publish.

## Release and beta tracks

**Pull Upstream** remains the authoritative release-track sync. It keeps
targeting the branch that dispatched it, normally `nora-0.2.0`, and uses
`mozilla-firefox/firefox` `release` as its upstream source.

**Pull Upstream Beta** runs weekly against `mozilla-firefox/firefox` `beta` and
targets the persistent `nora-beta` branch. If that branch does not exist, the
workflow bootstraps it from the configured authoritative release branch. Each
beta update is opened or updated as a PR into `nora-beta`; no full Runtime
build is part of this lane. Its purpose is early detection of upstream
content and required-patch conflicts while the upstream major version is still
in beta.

Resolve beta lane patch conflicts by updating the relevant
`.github/patches/upstream/*.patch` files and their digests in
`.github/qa/source-policy.json` on the beta sync branch. If integration fails
before the workflow can publish that branch, cut a repair branch from
`nora-beta`, apply the patch/policy fix there, and open it toward `nora-beta`;
once merged, the next beta sync builds on the repaired target. Those commits
are the canonical carry-over input for the later release sync. When the release track
reaches the same upstream major, copy or cherry-pick the reviewed beta-track
patch/policy commits before resolving any remaining release-only delta. Do not
copy beta-only feature or unlock commits unless they have been separately
approved for the release Runtime.

The selected track is recorded in `.github/runtime-upstream.json` as
`upstream.tracking_ref`. A beta-integrated branch must say `refs/heads/beta`;
the authoritative release integration must say `refs/heads/release`.

## Source and contract checks

Record the candidate commit SHA and the upstream commit/version in
`.github/runtime-upstream.json`. Keep the patch inventory, order and SHA-256
checks in `.github/qa/source-policy.json` intact. A changed patch must be reviewed
and have its policy digest updated; never ignore an application failure.

Run **QA3 Runtime contracts (shadow)** on the candidate. Inspect the actual test
and preflight steps and the uploaded `contracts.exit-code`, `contracts.log` and
`preflight.json`, rather than relying only on the workflow's overall status:
this is a shadow job with `continue-on-error`. A preflight PASS is not native
qualification or publication authorization.

## Native source validation without publication

Use **Validate Runtime Source** (`validate-runtime-source.yml`) against the
candidate ref. The workflow supports manual dispatch and pushes under
`codex/runtime-build/**` when its configured source/policy/workflow paths change.
Keep a validation branch bound to the exact candidate SHA and verify that the
run's `head_sha` matches before interpreting its results.

The existing matrix builds optimized, non-PGO Runtime artifacts for Windows
x86_64, Linux x86_64/aarch64 and macOS universal, and verifies the Windows, Linux,
macOS Intel and macOS ARM artifacts on their respective runners. Preserve the
resolved build ID and record each run, attempt, artifact ID and digest.

This workflow does not publish a release. Its success does not replace PGO,
debug, signing, final Floorp package or behavioral regression validation. Keep
those results separate, and do not update a release lock to unrelated or
unverified artifacts. After a candidate change, obtain fresh evidence for the
new SHA rather than reusing qualification from the previous source cohort.
