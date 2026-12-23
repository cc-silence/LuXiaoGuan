"""Application publication slots; Windows keeps its shipped channel keys.

Linux ships two variants (linux_debian, linux_mint) with independent update
channels ``linux_debian-x64`` / ``linux_mint-x64``. The signed manifest
payload platform stays ``linux-x64`` for both, because already published
Linux clients strictly verify that value; the variant travels in the signed
``variant`` field and in the channel/storage identity. The legacy
``linux-x64`` channel is the Debian channel: pre-variant clients and
packages were Debian builds, so they keep receiving Debian updates.
"""
PLATFORMS = frozenset({"win-x64", "linux-x64", "linux_debian-x64", "linux_mint-x64"})
LINUX_VARIANTS = ("linux_debian", "linux_mint")
LEGACY_LINUX_PLATFORM = "linux-x64"
APPLICATION_CHANNELS = {
    "channel/stable.json": ("win-x64", "stable"),
    "channel/manifest.json": ("win-x64", "alpha"),
    "channel/linux_debian-x64/stable.json": ("linux_debian-x64", "stable"),
    "channel/linux_debian-x64/alpha.json": ("linux_debian-x64", "alpha"),
    "channel/linux_mint-x64/stable.json": ("linux_mint-x64", "stable"),
    "channel/linux_mint-x64/alpha.json": ("linux_mint-x64", "alpha"),
}
# Pre-split Linux channel keys, retained so storage cleanup still protects
# whatever they reference; they belong to the Debian variant.
LEGACY_LINUX_CHANNELS = {
    "channel/linux-x64/stable.json": ("linux_debian-x64", "stable"),
    "channel/linux-x64/alpha.json": ("linux_debian-x64", "alpha"),
}


def variant_platform(variant):
    if variant not in LINUX_VARIANTS:
        raise ValueError("Unsupported Linux variant")
    return variant + "-x64"


def normalize_linux_variant(value):
    """Variant recorded inside a package/descriptor; missing means legacy Debian.

    A present but unknown value (including an empty string or a non-string)
    is an identity error, never silently Debian: that would route a Mint
    package onto the Debian channel.
    """
    if value is None:
        return "linux_debian"
    if value not in LINUX_VARIANTS:
        raise ValueError("Unsupported Linux variant: %r" % (value,))
    return value


def signed_linux_variant(value):
    """Variant from a signed manifest; absent/empty is a legacy Debian build."""
    if value in (None, ""):
        return "linux_debian"
    return normalize_linux_variant(value)


def baseline_linux_variant(baseline):
    """Variant of an installed/bundled baseline dict (missing = legacy Debian)."""
    if not isinstance(baseline, dict):
        raise ValueError("Invalid Linux baseline")
    return normalize_linux_variant(baseline.get("variant"))


def require_same_linux_variant(installed, incoming, what="Linux update"):
    """Defense in depth: an update must stay on the installed variant."""
    installed = normalize_linux_variant(installed)
    incoming = normalize_linux_variant(incoming)
    if installed != incoming:
        raise ValueError(
            "%s variant %s does not match the installed %s package"
            % (what, incoming, installed))
    return incoming


def channel_platform(payload):
    """Channel identity for a manifest payload or release descriptor."""
    platform = validate_platform(payload.get("platform", "win-x64"))
    if platform != LEGACY_LINUX_PLATFORM:
        return platform
    return variant_platform(signed_linux_variant(payload.get("variant")))


def payload_platform(channel):
    """Signed payload platform expected on a channel."""
    validate_platform(channel)
    return LEGACY_LINUX_PLATFORM if channel.startswith("linux") else channel


def channel_variant(channel):
    """Linux variant owning a channel, or None for Windows."""
    validate_platform(channel)
    if channel == LEGACY_LINUX_PLATFORM:
        return "linux_debian"
    return channel[:-4] if channel in ("linux_debian-x64", "linux_mint-x64") else None


COMPATIBILITY_CHANNELS = {
    "channel/compat-win-x64-alpha.json": ("win-x64", "alpha"),
    "channel/compat-win-x64-stable.json": ("win-x64", "stable"),
}
RETAINED_APPLICATION_CHANNELS = {**APPLICATION_CHANNELS, **LEGACY_LINUX_CHANNELS, **COMPATIBILITY_CHANNELS}


def compatibility_key(platform,channel):
    for key,identity in COMPATIBILITY_CHANNELS.items():
        if identity==(platform,channel):return key
    raise ValueError('No legacy compatibility bridge for this platform/channel')


def validate_platform(value):
    if value not in PLATFORMS:
        raise ValueError("Unsupported release platform")
    return value


def release_channel(version, *, legacy=False):
    from .manifest import version_key
    stage = version_key(version)[1]
    if stage == 4:
        return "stable"
    if stage == 1 or legacy and stage < 4:
        return "alpha"
    raise ValueError("Only formal and alpha application releases may be published")


def channel_key(platform, channel):
    validate_platform(platform)
    if platform == LEGACY_LINUX_PLATFORM:
        platform = "linux_debian-x64"
    for key, identity in APPLICATION_CHANNELS.items():
        if identity == (platform, channel):
            return key
    raise ValueError("Unsupported release channel")


def manifest_endpoint(platform):
    validate_platform(platform)
    return "/manifest" if platform == "win-x64" else "/manifest?platform=" + platform


def archive_key(platform, digest, name):
    import re
    validate_platform(platform)
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid archive fingerprint")
    if not re.fullmatch(r"(?:RouterManager|LuXiaoGuan)_v[0-9A-Za-z._-]+\.zip", name):
        raise ValueError("Invalid archive name")
    prefix = "files/" if platform == "win-x64" else "files/" + platform + "/"
    return prefix + digest + "/" + name
