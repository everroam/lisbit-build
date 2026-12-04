# Lisbit Builds and Releases

This repository contains Lisbit's cloud release workflows, not application source.
Official downloads: https://lisbit.app. Please [open an issue](https://github.com/everroam/lisbit-build/issues)
to report a problem or share feedback.

## Automatic application releases

Once enabled, `automatic.yml` polls private main every 15 minutes for accepted
user-facing deliveries. It never approves/merges changes. Exact-tree Linux
validation must pass before it reserves a version and dispatches release.yml
from trusted build main, binding all builds/publication to that exact source SHA.
Documentation/tests-only changes do not release. Direct product commits on main
also qualify; main acceptance is the maintainer trust boundary.

The current release phase is **Beta**. Stable is a later phase configuration,
not a per-release approval. There is one fixed update feed, not two isolated
channels; returning to Beta after stable tags/feeds exist is rejected.

All jobs reuse the existing main-only `release` Environment and credentials,
without required reviewers. This policy also removes the old approvals for
explicit recovery, mirror and tools. No new PAT, source-write credential,
secret migration, frozen branch or widened secret scope is required.
Build main remains protected against deletion/force pushes.

Before enabling, merge the matching private helpers, set repository variables
`APP_RELEASE_CHANNEL=beta`, `AUTO_RELEASE_START_SHA` to source main at activation
and `AUTO_RELEASE_ENABLED=true`. Enable Automatic application releases in Actions.
Manual **Run workflow** with no input performs read-only readiness. If cron is
delayed, an operator may explicitly set `wake_beta_sha` on build `main` to the
full eligible source main SHA. This wakes the same serialized Beta coordinator;
it does not skip cloud acceptance or select a different release candidate.
Historical deliveries are excluded by the baseline.

The coordinator writes state on build `release-state`, reserves immutable build
version tags and applies package/changelog metadata only in disposable runner
workspaces. It never commits/tags private source. Prepared state binds exact SHA,
version, notes and successful cloud acceptance. Manual ref/tag/mode overrides
cannot replace that preparation in the automatic Beta/stable route.

All three builds/four targets and signature/hash checks must succeed before
Publish. Official files are uploaded/read back, the five installer mirror assets
verified, and update manifests promoted **last**. Failures before promotion never
advance feeds. The four manifest writes are not an atomic storage transaction;
partial network failures during promotion are reported as failures.

Only after exact successful build/publish jobs and independent official-download,
signed-update, feed and mirror verification does the coordinator persist a
verified version/SHA/run/URL report. Failed or uncertain work stays pending and
blocks duplicate releases rather than blindly retrying. Actions summaries and
durable state remain readable with chat closed. GitHub schedules are best-effort,
may be disabled after inactivity and depend on Actions/credential availability.

## Explicit recovery operations

`release.yml` also offers legacy tagged app recovery, installer-only mirror
backfill without R2 writes, and standalone speech-tool builds. These are explicit
operations, not automatic product delivery. Mirror assets contain installers
only; no source code, updater manifests/deltas or Actions artifacts are uploaded.
Build failures expose fixed stage codes, never private command output.

For tools mode leave tag empty. To publish existing staged tool completions
without rebuilding, provide the original numeric run ID in `tools_run_id`.
Unavailable targets remain manual; conflicting immutable package bytes fail.

This repository has exactly two workflows, `auto_release.py` and this README.
Application implementation and detailed operational instructions remain private.
