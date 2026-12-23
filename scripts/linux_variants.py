"""Linux release variants: linux_debian (existing) and linux_mint (new).

Both variants ship the same application code and keep the internal update
platform identifier ``linux-x64``; the variant only selects the build host
admission, packaging configuration files, stage directory and archive name
tag. Renaming the former plain "linux" release to ``linux_debian`` must not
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


def stage_roots(name=None):
    variant = get_variant(name)
    return (variant["stage_root"],) + LEGACY_STAGE_ROOTS.get(variant["name"], ())
