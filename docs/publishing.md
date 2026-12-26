# Publishing software and offline bundles

The owner's request to publish includes validation, upload, channel switching and public readback. This policy was confirmed on 2026-11-06 and supersedes the Cloudflare-only offline retention text in historical delivery reports.

## Destinations

- Software full ZIP: identical bytes on Cloudflare and https://github.com/luxiaoguan-ui/luxiaoguan-publish .
- Offline common/capture ZIPs and signed notices: GitHub only, retaining the current bundle per kind. The owner authorized retirement and removal of legacy Cloudflare offline archives, signatures and channels on 2026-12-12; they are no longer protected retention resources.
- No application source, user configuration, test credentials or publisher credentials belong in the public release repository.
- GitHub public alpha assets are permitted, but the application must request only stable notices without a testing code. A valid code enables the signed alpha notice. The code is never sent to GitHub or its asset CDN.

## Routine commands

Run from RouterManager_python with the pinned .venv interpreter. Read project AGENTS.md first.

1. Application versions are source-controlled in `modules/platform_versions.py`: `WINDOWS_VERSION`, `LINUX_DEBIAN_VERSION`, and `LINUX_MINT_VERSION`. Small updates increment only the affected platform's version. A coordinated major update must change all three constants to the same target version in one source change, then build each platform from that commit. `main.APP_VERSION` resolves the current platform/package version; builders select their platform explicitly (`build_release.py` uses Windows, `build_linux_release.py --variant` uses Debian or Mint). Run `.venv/Scripts/python.exe scripts/build_release.py` for Windows. Use the platform builder's built-in tests. Packaging and publication require no additional test selection based on source changes. Do not reuse an older ZIP after changing source. Do not add downloaded offline bundles to a normal software update ZIP.
2. Write release notes as UTF-8 (Chinese via Unicode escapes on Windows), then run:

```
.venv/Scripts/python.exe scripts/manage_publishing.py publish-app --channel alpha --archive <verified-software.zip> --notes-file <notes.txt>
.venv/Scripts/python.exe scripts/manage_publishing.py publish-offline --kind common --archive <verified-common.zip> --coverage <matching-coverage.json>
.venv/Scripts/python.exe scripts/manage_publishing.py publish-offline --kind capture --archive <verified-capture.zip> --coverage <matching-coverage.json>
```

Use `--channel stable` only for a stable version requested by the owner. Dependency-only publication does not require rebuilding unchanged dependency catalogs, but must verify actual ZIP/report/coverage and signed minimum application version. Never weaken a compatibility floor.

3. The coordinator verifies the dedicated publishing account and uploads immutable files. For stable and alpha software, probe the first four ZIP bytes and total size anonymously on both hosts before switching notices. Compare GitHub's reported digest when available. Do not download whole software archives during publication. Offline assets and signed notices retain full verification. Software uses exactly the same signed notice on both hosts, containing a signed GitHub mirror. Channel notices are release assets on the `update-channels` tag. Immutable software tags are `app-<platform>-<version>` and offline tags include kind and full SHA256.
4. Check that no-code stays stable, wrong code fails, valid code offers alpha and proxy failure reaches GitHub direct. Clients verify the full download against the signed size and SHA256 before installation. Desktop and native functional acceptance on Windows and Linux belongs to the owner. Agent-run desktop acceptance is not a packaging or publication prerequisite. Record only checks actually performed. Legacy Cloudflare offline resources may be retired under the owner authorization above.
5. Record public URLs, versions, sizes, hashes, test scope and any unverified platform limitations. Receipts live under build/publishing. Offline publication refreshes docs/offline-packages/support.json and support.txt automatically.

## Resumable transfers

The owner required resumable publication transfers on 2026-12-13. A dropped proxy connection must never throw away verified progress.

- Anonymous public-byte verification and every archive download resume from the verified partial offset with HTTP Range plus same-route retries, then fall back to the remaining routes. A partial file is trusted only after the signed size and SHA256 match; a mismatch stays terminal.
- Cloudflare object uploads through the R2 REST API are atomic whole-object PUTs: an interrupted request stores nothing, so immutable keys resend the identical bytes on the same route (bounded attempts) before moving to the next route. That REST identity has no multipart resume; do not add new credentials or weaken TLS to obtain one. The receipt keeps the failed stage so a retried publication resumes there instead of rebuilding.
- Only connection resets, timeouts and proxy failures are retryable. Version, platform, size, hash, signature and redirect mismatches stop publication.
- Size full-ZIP transfer deadlines to the configured proxy's real throughput (3600 s per transfer), not a fixed 15-minute cap.

## Failure handling

Never call a one-host result complete. Keep the existing receipt and reconcile the signed channel and immutable bytes before retrying. The publisher lock prevents concurrent local publication. GitHub immutable assets must match their existing digest; mismatches stop rather than overwrite. Mutable channel assets are backed up before replacement. TLS/signature/hash failures remain terminal.

Cloudflare is limited to 1,000,000,000 peak bytes by project policy, including the protected software compatibility bridge. Insufficient space must not cause deletion of stable software, the protected bridge or another platform's active release. Legacy offline resources may be removed under the owner authorization above. Existing alpha maintenance/recovery rules apply only to its own slot.

GitHub publisher authorization is isolated in the Windows credential vault. Source Git remotes and accounts are unchanged. Do not run gh auth setup-git. The public release repo is initialized with a release-only README when empty; application source stays in its existing repository.

The owner confirmed on 2026-12-12 that Windows and Linux desktop/native functional acceptance is their responsibility and must not block requested packaging or publication on agent-run acceptance markers. Retain structural package checks, platform and architecture checks, Linux ELF and permission checks, signatures, hashes and public-byte verification. Never invent acceptance results or set acceptance markers to true without evidence; shared Windows transport tests are not Debian native validation.

Windows and Linux application builds and publication omit the comparison of packaged Python bytecode with source files. Linux builds also omit the before-and-after source inventory comparison.

Offline bundle checks/downloads keep the existing user-selected proxy/direct channels. The software CF-proxy-to-GitHub-direct policy must not silently disable offline download proxy settings.
