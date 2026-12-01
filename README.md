# Lisbit Builds and Releases

This is the build and release repository for Lisbit. It does not contain the application source code.

Please [open an issue](https://github.com/everroam/lisbit-build/issues) to report a problem or share feedback.

## Releases

Once configured and explicitly enabled, `automatic.yml` polls for new user-facing
feature/fix/performance PRs accepted and merged into the private release line.
It never approves or merges PRs. Exact-tree Linux cloud validation runs without
signing/upload/write credentials. A separate trusted coordinator allocates the
next version, writes changelog and durable private state, reserves an immutable
source tag, and dispatches the frozen `app-release` branch with the exact SHA.
Normal successful application releases need no release phrase, per-release
GitHub approval, open chat or user's Mac. Documentation/test-only changes and
state/version writes do not trigger another release.

The configured release phase supports Beta or stable; the current phase is Beta.
There is one fixed update feed, not two isolated channels. Switching to stable is
a later release-line configuration change; returning to Beta after a stable tag
or feed exists is rejected. This workflow change does not promote beta.17.

Reuse the existing main-only environments without widening their branch rules:
`beta-source` for read-only Linux validation, `beta-release` only for trusted
version/state coordination, not signing/upload credentials. Do not create the
superseded `app-automation` / `app-validation` environments. Before enabling,
create only `app-source` and `app-release`, restricted to Branch `app-release`.
Freeze that dedicated policy branch against updates, deletion and force pushes,
with no bypass actors. Keep the working `main` writable by its sole maintainer;
its active main-integrity rule prevents only deletion/non-fast-forward updates.
No second reviewer is required. Configure scoped credentials directly in
environment settings, never repository-wide secrets. The new environments,
frozen branch and activation are not provisioned by YAML alone.
The existing `release` environment and its approvals remain unchanged for
explicit recovery, mirror backfills and standalone tools.

Before granting signing/upload credentials, the trusted entry checks the phase,
strict fresh tag, exact source/main ancestry, package/changelog, version-only
preparation, trusted release-policy hashes and successful acceptance status on
the exact parent SHA. Ref/tag/mode overrides cannot bypass those checks. All
three builds must succeed; build/publication checkouts use the verified SHA.

Publication verifies archive/delta signatures and all staged platform hashes,
reads official distribution files back, then verifies the GitHub installer mirror
before writing update manifests last. Success is recorded only after all four
public manifests match staging; the run summary identifies the exact version/SHA.
The four manifest writes are not a storage transaction: a network failure during
promotion can leave a partial feed and must be reported as failure, never success.

The coordinator independently checks the exact run and public downloads,
signed update archives/deltas, manifests and five mirror assets before saving a
verified report. Failed/uncertain dispatches or publication remain pending and
block replay rather than allocate duplicate releases. Durable reports and run
summaries identify version, SHA and URLs; dispatch success is not publication.
GitHub schedules are best-effort, may be disabled after public-repository
inactivity, and depend on Actions availability and unexpired credentials.

This repository contains `.github/workflows/release.yml`,
`.github/workflows/automatic.yml`, `auto_release.py` and `README.md`.
Application implementation and detailed operational instructions stay private.
GitHub Releases mirror installers only. Official downloads are linked from https://lisbit.app;
the update feed and distribution files are served by dl.lisbit.app.
Select mirror mode with a tag to backfill installers without rebuilding or publishing to R2.
No source code or Actions artifacts are uploaded.

The optional tools operation builds and publishes standalone speech tools through a separate approval. Tool artifacts are hosted on the download service; GitHub Releases continue to mirror application installers only.

For tools mode, leave the tag empty; it does not select the tool source version. Failed operations expose only a fixed stage code, without command output or diagnostics.

Tool publication accepts every completed platform; unavailable platforms stay manual. To publish existing staged results without rebuilding, select tools mode and provide the original run ID in tools_run_id. Leave tools_run_id empty for a new build.
