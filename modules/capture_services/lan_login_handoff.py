"""Shared original-login handoff after LAN changes or initial security setup."""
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
    _disconnect_original(service, task, result, "LAN IP \u5df2\u4fee\u6539")


def disconnect_after_configuration(service, task, result):
    if task[1] == "common_save":
        disconnect_after_lan_change(service, task, result)
    elif task[1] == "policy_apply" and task[2].get("review", {}).get("kind") == "initial":
        verified = result.get("applied") is True and result.get("outcome") == "applied"
        submitted = (result.get("saved") is True and result.get("await_reconnect") is True
                     and result.get("outcome") == "reconnect")
        if verified or submitted:
            _disconnect_original(service, task, result, "\u521d\u59cb\u5b89\u5168\u8bbe\u7f6e\u5df2\u6267\u884c")


def _disconnect_original(service, task, result, reason):
    owner, ssh = service.owner, service.manager.ssh
    if owner._shutting_down or ssh._client is not task[4] or ssh.host_fingerprint != task[3]:
        return
    for queued in tuple(service.queue):
        service.cancel(queued[0])
    if owner._shutting_down or ssh._client is not task[4] or ssh.host_fingerprint != task[3]:
        return
    result["relogin_required"] = True
    result["logout_requested"] = owner.disconnect_openwrt_async()
    result["note"] = result.get("note") or reason
    if result["logout_requested"]:
        result["note"] += "\n" + reason + "\uff0c\u6b63\u5728\u9000\u51fa\u5f53\u524d\u767b\u5f55\u3002\u8bf7\u5230\u201c\u8def\u7531\u5668\u767b\u5f55\u201d\u6309\u4e0a\u8ff0\u63d0\u793a\u91cd\u65b0\u767b\u5f55\u3002"
    else:
        result["note"] += "\n" + reason + "\uff0c\u4f46\u9000\u51fa\u767b\u5f55\u672a\u80fd\u542f\u52a8\u3002\u8bf7\u624b\u52a8\u65ad\u5f00\uff0c\u6309\u4e0a\u8ff0\u63d0\u793a\u91cd\u65b0\u767b\u5f55\u3002"
