"""End the original login after a verified LAN address change on either OS."""
from ipaddress import ip_interface


def _addresses(values):
    addresses = set()
    for key in ("ipaddr", "ip6addr"):
        entries = values.get(key, [])
        if isinstance(entries, str):
            entries = [entries] if entries else []
        try:
            addresses.update(str(ip_interface(entry).ip) for entry in entries)
        except (TypeError, ValueError):
            return None
    return addresses


def disconnect_after_lan_change(service, task, result):
    if task[1] != "common_save":
        return
    arguments = task[2]
    review = arguments.get("review", {})
    if (review.get("config") != "network" or arguments.get("apply") is not True
            or result.get("saved") is not True or result.get("applied") is not True
            or result.get("checked_apply") is not True
            or result.get("outcome") in {"restored", "uncertain"}):
        return
    previous = _addresses(review.get("values", {}))
    updated = _addresses(arguments.get("values", {}))
    if previous is None or updated is None or previous == updated:
        return
    owner, ssh = service.owner, service.manager.ssh
    if owner._shutting_down or ssh._client is not task[4] or ssh.host_fingerprint != task[3]:
        return
    for queued in tuple(service.queue):
        service.cancel(queued[0])
    if owner._shutting_down or ssh._client is not task[4] or ssh.host_fingerprint != task[3]:
        return
    result["relogin_required"] = True
    result["logout_requested"] = owner.disconnect_openwrt_async()
    if result["logout_requested"]:
        result["note"] += "\nLAN IP \u5df2\u4fee\u6539\uff0c\u6b63\u5728\u9000\u51fa\u5f53\u524d\u767b\u5f55\u3002\u8bf7\u5230\u201c\u8def\u7531\u5668\u767b\u5f55\u201d\u4f7f\u7528\u65b0\u5730\u5740\u91cd\u65b0\u767b\u5f55\u3002"
    else:
        result["note"] += "\nLAN IP \u5df2\u4fee\u6539\uff0c\u4f46\u9000\u51fa\u767b\u5f55\u672a\u80fd\u542f\u52a8\u3002\u8bf7\u624b\u52a8\u65ad\u5f00\uff0c\u4f7f\u7528\u65b0\u5730\u5740\u91cd\u65b0\u767b\u5f55\u3002"
