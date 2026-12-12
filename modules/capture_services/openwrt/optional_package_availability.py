"""Check optional web roots only after complete official APK indexes are loaded."""

from .apk_metadata import read_apk_index
from .signal_manager import SignalError

# Optional OTHER tools only. Mandatory common/capture roots must never enter here.
OPTIONAL_WEB_PACKAGES = frozenset({
    "luci-app-ttyd", "luci-app-filebrowser", "luci-app-uhttpd", "luci-app-upnp",
    "luci-app-dnscrypt-proxy", "luci-app-zerotier",
})
DEFAULT_FEEDS = ("target", "base", "packages", "luci")
_WEB_LABELS = {
    "luci-app-dnscrypt-proxy": "DNSCrypt 网页配置插件",
    "luci-app-zerotier": "ZeroTier 网页配置插件",
}



class OptionalWebPackageUnavailable(SignalError):
    """A requested optional root is absent from successfully read exact indexes."""

    def __init__(self, release, packages):
        self.release = release
        self.packages = tuple(packages)
        labels = tuple(_WEB_LABELS.get(name, "网页插件") + "（" + name + "）"
                       for name in self.packages)
        super().__init__(
            "environment",
            "当前系统版本 OpenWrt " + release + " 的官方软件源暂未提供此网页插件："
            + "、".join(labels)
            + "。本项未执行安装。网页插件用于在路由器管理网页中配置对应服务；"
              "服务本体是否已安装，请查看对应服务的检测结果。"
        )


def _check_cancel(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise SignalError("cancelled", "网页插件可用性检查已取消。")


def ensure_optional_web_packages(wanted, release, adb_files, cancel_event=None,
                                 *, expected_feeds=DEFAULT_FEEDS):
    """Raise only after all expected indexes prove a requested web root absent.

    Call after downloading every official repository for the exact device. This
    helper performs no network access and never converts download/parse failures
    into package absence. It does not resolve native dependencies or providers.
    """
    _check_cancel(cancel_event)
    requested = tuple(dict.fromkeys(name for name in wanted if name in OPTIONAL_WEB_PACKAGES))
    if not requested:
        return
    if not isinstance(release, str) or not release.strip():
        raise ValueError("Missing exact firmware release for optional package check")
    expected_feeds = tuple(expected_feeds)
    if (not expected_feeds or len(expected_feeds) != len(set(expected_feeds))
            or not set(expected_feeds).issubset(DEFAULT_FEEDS)
            or not {"base", "packages", "luci"}.issubset(expected_feeds)):
        raise ValueError("Incomplete official repository policy for optional package check")
    if set(adb_files) != set(expected_feeds):
        raise ValueError("Official repository indexes are incomplete; package availability is unknown")
    found = set()
    for feed_name in expected_feeds:
        _check_cancel(cancel_event)
        rows = read_apk_index(adb_files[feed_name], names=requested, cancel_event=cancel_event)
        found.update(row["name"] for row in rows)
    _check_cancel(cancel_event)
    ensure_optional_web_entries(requested, release, found, cancel_event)


def ensure_optional_web_entries(wanted, release, available_names, cancel_event=None):
    """Check names from already completely read official APK or opkg indexes.

    The caller must establish exact release identity and complete, successful
    repository reads first. Never pass partial results after a fetch error.
    """
    _check_cancel(cancel_event)
    requested = tuple(dict.fromkeys(name for name in wanted if name in OPTIONAL_WEB_PACKAGES))
    if not requested:
        return
    if not isinstance(release, str) or not release.strip():
        raise ValueError("Missing exact firmware release for optional package check")
    names = set(available_names)
    _check_cancel(cancel_event)
    missing = tuple(name for name in requested if name not in names)
    if missing:
        raise OptionalWebPackageUnavailable(release, missing)


def run_optional_online(online, wanted, device):
    """Confirm native unknown-package reports against complete official indexes.

    This route switch is an availability check, not evidence of network failure.
    Signature, dependency, cancellation, and third-party errors retain semantics.
    """
    from .signal_manager import SignalError
    from .package_manager import package_error_reason

    wanted = tuple(wanted)
    eligible = (str(getattr(device, "distribution", "")).strip().casefold() == "openwrt"
                and wanted and all(name in OPTIONAL_WEB_PACKAGES for name in wanted))
    try:
        return online()
    except SignalError as error:
        if not eligible or error.code not in {"transport", "environment"}:
            raise
        unknown = package_error_reason("Unknown package")
        diagnostic = getattr(error, "package_diagnostic", "")
        if unknown not in str(error):
            raise
        if diagnostic and package_error_reason(diagnostic) != unknown:
            raise
        retry = SignalError(
            "offline_retry",
            "路由器软件源报告未找到所选网页插件，需要完整核对当前系统版本 OpenWrt "
            + str(getattr(device, "version", "")) + " 的官方软件源后再判断是否提供。",
        )
        if diagnostic:
            retry.package_diagnostic = diagnostic
        retry.availability_check = True
        raise retry from error
