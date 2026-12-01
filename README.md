# Lisbit Builds and Releases

This is the build and release repository for Lisbit. It does not contain the application source code.

Please [open an issue](https://github.com/everroam/lisbit-build/issues) to report a problem or share feedback.

## Releases

Only an explicit release request starts an application release; merging a PR does not.
The private release task dispatches this workflow from main with mode=beta, a new
strict vMAJOR.MINOR.PATCH-beta.N tag and its exact source_sha. Beta preflight checks
the tag, package version, changelog, private main ancestry and current public feed
before any signing/upload environment is available. All three builds must succeed.
Build and publication use the verified source SHA, not a second tag resolution.

Beta uses main-only beta-source (read-only source key) and beta-release (signing
and upload credentials) environments without reviewers. The account owner must
configure these environments before use; no repository-wide secrets are needed.
Normal release, mirror and tools still use the reviewed release environment.
Changing a dispatch ref/tag/mode cannot turn those operations into an unreviewed Beta.
Stable releases still require separate build and publication approvals.

Publication verifies archive/delta signatures and all staged platform hashes,
reads official distribution files back, then verifies the GitHub installer mirror
before writing update manifests last. Success is recorded only after all four
public manifests match staging; the run summary identifies the exact version/SHA.
The four manifest writes are not a storage transaction: a network failure during
promotion can leave a partial feed and must be reported as failure, never success.

This repository contains only `.github/workflows/release.yml` and `README.md`.
Implementation and operational instructions stay in the private repository.
GitHub Releases mirror installers only. Official downloads are linked from https://lisbit.app;
the update feed and distribution files are served by dl.lisbit.app.
Select mirror mode with a tag to backfill installers without rebuilding or publishing to R2.
No source code or Actions artifacts are uploaded.

The optional tools operation builds and publishes standalone speech tools through a separate approval. Tool artifacts are hosted on the download service; GitHub Releases continue to mirror application installers only.

For tools mode, leave the tag empty; it does not select the tool source version. Failed operations expose only a fixed stage code, without command output or diagnostics.

Tool publication accepts every completed platform; unavailable platforms stay manual. To publish existing staged results without rebuilding, select tools mode and provide the original run ID in tools_run_id. Leave tools_run_id empty for a new build.
