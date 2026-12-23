"""Linux release variants: linux_debian (existing) and linux_mint (new).

Both variants ship the same application code. Each variant owns an
independent update channel (``linux_debian-x64`` / ``linux_mint-x64``); the
signed manifest payload platform stays ``linux-x64`` with a signed
``variant`` field, and legacy ``linux-x64`` clients map to Debian. The
variant also selects the build host admission, packaging configuration
files, stage directory and archive name tag. Renaming the former plain "linux" release to ``linux_debian`` must not
change the Debian package contents.
"""

VARIANTS = {
    "linux_debian": dict(
        name="linux_debian",
        label="Debian 12/13",
        archive_tag="linux_debian-x64",
        spec="RouterManager-linux_debian.spec",
        requirements="requirements-linux_debian.txt",
        ci_requirements="requirements-linux_debian-ci.txt",
        stage_root="build/linux_debian/releases",
        # The verified private interpreter for Debian 12 stays where existing
        # build environments already keep it; only release stages moved.
        runtime_pointer="build/debian12/python-runtime/current.json",
        wsl_distro="RouterManager-Debian12",
        wsl_workdir="~/routermanager-build-review-20261209",
    ),
    "linux_mint": dict(
        name="linux_mint",
        label="Linux Mint 21/22",
        archive_tag="linux_mint-x64",
        spec="RouterManager-linux_mint.spec",
        requirements="requirements-linux_mint.txt",
        ci_requirements="requirements-linux_mint-ci.txt",
        stage_root="build/linux_mint/releases",
        runtime_pointer=None,
        wsl_distro="Ubuntu-22.04",
        wsl_workdir="~/routermanager-linux_mint-build",
    ),
}

DEFAULT_VARIANT = "linux_debian"
# Stage roots written before the linux_debian rename; cleanup keeps them
# readable so an older verified candidate is never silently orphaned.
LEGACY_STAGE_ROOTS = {"linux_debian": ("build/debian12/releases",)}


def get_variant(name=None):
    key = DEFAULT_VARIANT if name is None else name
    try:
        return VARIANTS[key]
    except KeyError:
        raise ValueError(
            "Unknown Linux variant: %r (expected one of %s)"
            % (name, ", ".join(sorted(VARIANTS)))
        ) from None


# Archive filename tags; the pre-split linux-x64 tag is a Debian build.
ARCHIVE_TAGS = {
    "linux-x64": "linux_debian",
    "linux_debian-x64": "linux_debian",
    "linux_mint-x64": "linux_mint",
}


def archive_variant(archive_name):
    """Variant from an archive filename's exact tag.

    The tag itself contains an underscore (``linux_mint-x64``), so it is
    matched with boundaries: preceded by ``_`` and followed by ``_`` or
    the ``.zip`` suffix, exactly once. Substring lookalikes such as
    ``..._xlinux_mint-x64_...`` or ``..._linux_mint-x64evil...``, and
    names carrying both variant tags, are rejected instead of guessed.
    """
    import re
    tags = [ARCHIVE_TAGS[tag] for tag in re.findall(
        r"_(linux_debian-x64|linux_mint-x64|linux-x64)(?=_|\.zip$)",
        archive_name)]
    if len(tags) != 1:
        raise ValueError(
            "Archive name must carry exactly one Linux variant tag: "
            + archive_name)
    return tags[0]


def stage_roots(name=None):
    variant = get_variant(name)
    return (variant["stage_root"],) + LEGACY_STAGE_ROOTS.get(variant["name"], ())


def build_host_compatibility(variant_name, release):
    """Which Mint releases a linux_mint build from this host can run on.

    The archive tag is the same either way, so the descriptor must record
    it: a build on the Mint 21 / Ubuntu 22.04 base (glibc 2.35) also runs
    on Mint 22, while a build on the Mint 22 / Ubuntu 24.04 base
    (glibc 2.39) does not run on Mint 21.
    """
    if variant_name != "linux_mint":
        return None
    release = release or {}
    release_id, version = release.get("ID"), release.get("VERSION_ID") or ""
    if (release_id == "ubuntu" and version == "22.04") or (
            release_id == "linuxmint" and version.split(".")[0] == "21"):
        return "linux-mint-21-and-22"
    if (release_id == "ubuntu" and version == "24.04") or (
            release_id == "linuxmint" and version.split(".")[0] == "22"):
        return "linux-mint-22-only"
    return "unknown-build-host"
