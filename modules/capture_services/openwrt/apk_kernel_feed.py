"""Supply only missing TUN support from the exact official APK kernel build."""
from dataclasses import dataclass
import hashlib
import re

from .apk_metadata import read_apk_index
from .candidate_policy import requires_candidate

_KERNEL = re.compile(r"([0-9]+\.[0-9]+\.[0-9]+)~([a-f0-9]{32})-r([1-9][0-9]*)")
_MARKER = "__LUXIAOGUAN_KERNEL_PACKAGES_END__"
_SNAPSHOT = r'''test -r /lib/apk/db/installed || exit 1
awk 'function emit() {
    if (pn || vn) {
        if (pn!=1 || vn!=1 || p=="" || v=="") { bad=1; return }
        if (p=="kernel" || p=="kmod-tun") print p "\t" v
    }
}
function reset() { p=""; v=""; pn=0; vn=0 }
BEGIN { reset() }
/^P:/ { pn++; p=substr($0,3) }
/^V:/ { vn++; v=substr($0,3) }
/^$/ { emit(); reset() }
END { emit(); if (bad) exit 1 }' /lib/apk/db/installed || exit 1
printf '%s\n' '__LUXIAOGUAN_KERNEL_PACKAGES_END__'
'''


def _cancel(event):
    if event is not None and event.is_set():
        from .signal_manager import SignalError
        raise SignalError("cancelled", "\u5185\u6838\u4f9d\u8d56\u6838\u5bf9\u5df2\u53d6\u6d88\u3002")


def _checked_call(callback, event, *args, **kwargs):
    """Preserve cancellation across bounded remote, download and decode calls."""
    _cancel(event)
    try:
        result = callback(*args, **kwargs)
    except RuntimeError:
        _cancel(event)
        raise
    _cancel(event)
    return result


def installed_kernel(stage, cancel_event=None):
    text = _checked_call(stage, cancel_event, "apk_kernel_packages", _SNAPSHOT, 20,
                         "\u8bfb\u53d6\u5185\u6838\u7ec4\u4ef6\u8eab\u4efd")
    lines = text.splitlines()
    if not lines or lines[-1] != _MARKER or _MARKER in lines[:-1]:
        raise ValueError("\u672a\u5b8c\u6574\u8bfb\u53d6\u5185\u6838\u7ec4\u4ef6\u4fe1\u606f\uff0c\u672a\u7ee7\u7eed\u5b89\u88c5\u3002")
    result = {}
    for line in lines[:-1]:
        name, separator, version = line.partition("\t")
        if (not separator or name not in {"kernel", "kmod-tun"} or not version
                or not re.fullmatch(r"[A-Za-z0-9_.+~\-]+", version) or name in result):
            raise ValueError("\u5185\u6838\u7ec4\u4ef6\u8bb0\u5f55\u65e0\u6548\u6216\u91cd\u590d\uff0c\u672a\u7ee7\u7eed\u5b89\u88c5\u3002")
        result[name] = version
    if "kernel" not in result:
        raise ValueError("\u65e0\u6cd5\u786e\u8ba4\u5df2\u5b89\u88c5\u5185\u6838\u7684\u5b8c\u6574\u6784\u5efa\u8eab\u4efd\u3002")
    return result


def _running_kernel(stage, cancel_event):
    return _checked_call(stage, cancel_event, "apk_running_kernel", "uname -r", 10,
                         "\u6838\u5bf9\u8fd0\u884c\u4e2d\u5185\u6838").strip()


@dataclass(frozen=True)
class TunRepository:
    kernel: str
    running: str
    version: str

    def verify_plan(self, planned):
        for name, version in planned:
            if name == "kernel" or name.startswith("kmod-") and name != "kmod-tun":
                raise ValueError("\u5b89\u88c5\u8ba1\u5212\u6d89\u53ca\u5176\u4ed6\u5185\u6838\u7ec4\u4ef6\uff0c\u5df2\u505c\u6b62\uff1a" + name)
            if name == "kmod-tun" and version != self.version:
                raise ValueError("kmod-tun \u7248\u672c\u4e0e\u5df2\u6838\u5bf9\u7684\u5185\u6838\u6e90\u4e0d\u4e00\u81f4\u3002")

    def verify_device(self, stage, cancel_event=None):
        current = installed_kernel(stage, cancel_event)
        if (current.get("kernel") != self.kernel or "kmod-tun" in current
                or _running_kernel(stage, cancel_event) != self.running):
            raise ValueError("\u5185\u6838\u6216 TUN \u7ec4\u4ef6\u72b6\u6001\u5df2\u6539\u53d8\uff0c\u8bf7\u91cd\u65b0\u68c0\u67e5\u540e\u5b89\u88c5\u3002")


def prepare_tun_repository(wanted, device, indexes, stage, fetch, cancel_event=None):
    """Only official stable ZeroTier/TUN requests may add an exact kernel feed.

    The installed database supplies the ABI; uname checks its running version.
    Neither the cached device snapshot nor a nearby release may select a module.
    """
    if not set(wanted).intersection({"zerotier", "kmod-tun"}):
        return None
    installed = installed_kernel(stage, cancel_event)
    if "kmod-tun" in installed:
        return None
    if requires_candidate(device):
        raise ValueError("\u5f53\u524d\u56fa\u4ef6\u4e0d\u662f\u5df2\u6838\u5bf9\u7684\u5b98\u65b9\u7a33\u5b9a\u7248\uff0c\u672a\u5c1d\u8bd5\u8865\u88c5\u5185\u6838\u6a21\u5757\u3002")
    match = _KERNEL.fullmatch(installed["kernel"])
    if match is None:
        raise ValueError("\u65e0\u6cd5\u8bc6\u522b\u5185\u6838\u5b8c\u6574\u6784\u5efa\u53f7\uff0c\u672a\u5b89\u88c5 kmod-tun\u3002")
    running, abi, revision = match.groups()
    if _running_kernel(stage, cancel_event) != running:
        raise ValueError("\u5df2\u5b89\u88c5\u5185\u6838\u4e0e\u8fd0\u884c\u4e2d\u5185\u6838\u4e0d\u4e00\u81f4\uff0c\u672a\u5b89\u88c5 kmod-tun\u3002")
    if "target" not in indexes:
        raise ValueError("\u7f3a\u5c11\u5df2\u6838\u5bf9\u7684\u76ee\u6807\u5e73\u53f0\u6e90\uff0c\u672a\u5b89\u88c5\u5185\u6838\u6a21\u5757\u3002")
    target_kernel = _checked_call(read_apk_index, cancel_event, indexes["target"],
                                  names={"kernel"}, cancel_event=cancel_event)
    architecture = getattr(device, "package_architecture", "")
    if (len(target_kernel) != 1 or target_kernel[0]["version"] != installed["kernel"]
            or target_kernel[0]["architecture"] != architecture):
        raise ValueError("\u5b98\u65b9\u56fa\u4ef6\u5185\u6838\u4e0e\u8bbe\u5907\u5b8c\u6574\u6784\u5efa\u8eab\u4efd\u4e0d\u5339\u914d\u3002")

    from .apk_package_feed import _MAX_INDEX_BYTES, _repository_sources, normalize_apk_profile
    target = getattr(device, "target", "")
    profile = normalize_apk_profile(getattr(device, "version", ""), architecture,
                                    getattr(device, "package_manager", ""))
    allowed = [base for name, base in _repository_sources(profile, target) if name == "target"]
    selected = indexes.base_urls["target"]
    if selected not in allowed:
        raise ValueError("\u5185\u6838\u6e90\u4e0e\u5f53\u524d\u56fa\u4ef6\u5e73\u53f0\u4e0d\u4e00\u81f4\u3002")
    root = selected.removesuffix("packages/")
    path = "kmods/" + running + "-" + revision + "-" + abi + "/"
    # The firmware parent table binds this exact index, not a neighboring ABI.
    sums = _checked_call(fetch, cancel_event, root + "sha256sums", timeout=60,
                         cancel_event=cancel_event, limit=_MAX_INDEX_BYTES)
    expected = None
    for line in sums.decode("utf-8").splitlines():
        value, separator, name = line.partition(" ")
        if separator and name.strip().lstrip("*") == path + "packages.adb":
            if not re.fullmatch(r"[a-fA-F0-9]{64}", value) or expected not in (None, value.lower()):
                raise ValueError("\u5b98\u65b9\u5185\u6838\u7d22\u5f15\u6821\u9a8c\u8bb0\u5f55\u65e0\u6548\u3002")
            expected = value.lower()
    if expected is None:
        raise ValueError("\u5b98\u65b9\u6ca1\u6709\u53d1\u5e03\u4e0e\u5f53\u524d\u5185\u6838\u6784\u5efa\u5339\u914d\u7684\u6a21\u5757\u7d22\u5f15\u3002")
    base = root + path
    raw = _checked_call(fetch, cancel_event, base + "packages.adb", timeout=60,
                        cancel_event=cancel_event, limit=_MAX_INDEX_BYTES)
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("\u5185\u6838\u6a21\u5757\u7d22\u5f15\u6821\u9a8c\u5931\u8d25\uff0c\u672a\u5b89\u88c5\u3002")
    rows = _checked_call(read_apk_index, cancel_event, raw, names={"kmod-tun"},
                         cancel_event=cancel_event)
    if len(rows) != 1:
        raise ValueError("\u5f53\u524d\u5b98\u65b9\u5185\u6838\u6e90\u672a\u63d0\u4f9b\u552f\u4e00\u7684 kmod-tun\u3002")
    row = rows[0]
    dependencies = row["depends"]
    if (row["architecture"] != architecture or len(dependencies) != 1
            or dependencies[0].get("name") != "kernel"
            or dependencies[0].get("version") != installed["kernel"]
            or dependencies[0].get("match") not in (0, 1)):
        raise ValueError("kmod-tun \u4e0e\u8bbe\u5907\u7684\u67b6\u6784\u6216\u5b8c\u6574\u5185\u6838\u6784\u5efa\u53f7\u4e0d\u5339\u914d\u3002")
    indexes["kmods"] = raw
    indexes.base_urls["kmods"] = base
    return TunRepository(installed["kernel"], running, row["version"])
