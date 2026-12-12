# Missing local bundle resources

Problem: a valid signed current.json could outlive its resource directory.
Repository loading raised an ordinary ValueError, which installation converted
to an environment failure. This prevented the existing network routes from
being considered.

The repository now distinguishes a verified receipt without any resolvable
resource directory. The common installer reports this condition and returns
the existing non-match result. Built-in base packages are still considered
where applicable, followed by the existing router-online and computer-download
routes. No proxy ordering, remote command, package selection, verification,
installed-library protection or installation strategy is changed.

Repository loading uses strict version discovery when no valid match exists: malformed
short-directory markers, unreadable locations, directory paths occupied by
files and links remain errors. Signature, catalog hash, object hash and cancel
errors remain failures. Valid matching resources remain usable beside unrelated
invalid date directories. Direct download and cleanup lookup retain their prior mode.
The receipt is retained; the fix does not delete resources or user files.

Compatibility scope: this is a PC-local repository preflight change shared by
Windows and Linux and independent of router model and CPU architecture. Existing
OpenWrt installation routes are reused unchanged. Reviewed the local exact-release
source record in offline-dependency-fallback-review-20261105.json and the actual
installation_sources.py call chain; no new OpenWrt command or capability claim
is introduced. No router access or internet requests were performed.

Validation uses real signed fixtures for common/capture bundles and opkg/apk,
then exercises the public source-selection chain. It covers missing directories,
built-in precedence, damaged metadata, links, signature rejection and permissions.
Environment: project .venv, Python 3.13, Debian 13.8. Windows 实机待复测;
Debian 12 and real-router network installation remain unverified. No build,
publication, Git commit or push was requested or performed.

Final validation: 51 focused tests passed; the four changed Python files compile
and the scoped diff whitespace check passes.
