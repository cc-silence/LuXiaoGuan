"""Shared, honest progress reporting for the three approved installation routes."""

def install_with_sources(local, online, computer, tell):
    from .signal_manager import SignalError
    if local is not None:
        tell("安装路线 1/3：正在匹配本机已下载的离线依赖包。", "info")
        local_source = local()
        if local_source:
            if isinstance(local_source, str):
                return local_source
            return "本机已下载的离线包"
        tell("未找到适配本次安装的本地离线包；安装路线 2/3：尝试由路由器联网更新软件源并安装。", "info")
    else:
        tell("本组仅支持联网安装：尝试由路由器联网更新软件源并安装。", "info")
    online_error = None
    try:
        online()
        return "路由器联网安装"
    except SignalError as exc:
        if exc.code != "offline_retry":
            tell("路由器在线安装未完成，已停止：" + str(exc), "error")
            raise
        online_error = exc
        skipped=getattr(exc,'route_skipped',False) is True
        label='\u5df2\u6309\u4ee3\u7406\u8bbe\u7f6e\u8df3\u8fc7\u8def\u7531\u5668\u76f4\u8fde\u5b89\u88c5\uff1a' if skipped else '\u8def\u7531\u5668\u8054\u7f51\u8def\u7ebf\u5931\u8d25\uff1a'
        if getattr(exc, 'availability_check', False) is True:
            label = ''
        tell(label+str(exc),'info' if skipped or getattr(exc, 'availability_check', False) is True else 'warning')
    if getattr(online_error, 'availability_check', False) is True:
        tell("正在通过电脑完整核对当前系统版本的官方软件源；确认提供后才会下载安装。", "info")
    else:
        tell(("安装路线 3/3：" if local is not None else "联网路线 2/2：") + "改由当前电脑下载和校验缺少的依赖，再传到路由器安装。", "warning")
    try:
        computer()
    except Exception as exc:
        diagnostic = _failed_routes_diagnostic(online_error, exc)
        from .optional_package_availability import OptionalWebPackageUnavailable
        if isinstance(exc, OptionalWebPackageUnavailable):
            exc.package_diagnostic = diagnostic
            raise
        # Keep cancellation and non-SignalError semantics for existing callers.
        if isinstance(exc, SignalError) and exc.code != "cancelled":
            label=('\u8def\u7531\u5668\u76f4\u8fde\u5b89\u88c5\u5df2\u6309\u4ee3\u7406\u8bbe\u7f6e\u8df3\u8fc7\uff1a'
                if getattr(online_error,'route_skipped',False) is True else '\u8def\u7531\u5668\u8054\u7f51\u5b89\u88c5\u5931\u8d25\uff1a')
            if getattr(online_error, 'availability_check', False) is True:
                label = ''
            failure = SignalError(exc.code,label+str(online_error)
                                  + '\n\u7535\u8111\u4e0b\u8f7d\u8f6c\u88c5\u5931\u8d25\uff1a'+str(exc))
            failure.package_diagnostic = diagnostic
            raise failure from exc
        exc.package_diagnostic = diagnostic
        raise
    return "电脑下载后传到路由器安装"


def report_verified(source, ready, tell):
    text = "安装后复测" + ("通过" if ready else "未通过")
    detail = ("本次最终安装路线：" + source) if source else "本次未完成任何安装路线"
    tell(text + "；" + detail + "。", "success" if ready else "error")


def network_retry_error(error):
    """Change route without dropping the original sanitized diagnostics."""
    from .signal_manager import SignalError
    retry = SignalError("offline_retry", str(error))
    diagnostic = getattr(error, "package_diagnostic", None)
    if diagnostic is not None:
        retry.package_diagnostic = diagnostic
    return retry


def _failed_routes_diagnostic(online_error, computer_error):
    """Retain both failed routes, bounded and sanitized before persistence."""
    from modules.log_services import sanitized_text
    from modules.display_privacy import Masker
    parts = []
    for label, error in (("router_online", online_error), ("computer_download", computer_error)):
        detail = getattr(error, "package_diagnostic", "") or str(error)
        if getattr(error,'route_skipped',False) is True:label+='_skipped'
        parts.append(label + "\n" + str(detail)[-8192:])
    return sanitized_text("\n\n".join(parts), Masker())


def package_batches(wanted):
    """Preserve single-bundle requests; partition mixed roots without duplicates."""
    from .bundle_specs import COMMON_ROOTS, CAPTURE_ROOTS
    wanted = tuple(dict.fromkeys(wanted))
    if not wanted:
        return ()
    names = set(wanted)
    if names.issubset(COMMON_ROOTS) or names.issubset(CAPTURE_ROOTS):
        return (wanted,)
    capture = tuple(name for name in wanted if name in CAPTURE_ROOTS)
    common = tuple(name for name in wanted if name in COMMON_ROOTS and name not in capture)
    other = tuple(name for name in wanted if name not in COMMON_ROOTS | CAPTURE_ROOTS)
    return tuple(batch for batch in (capture, common, other) if batch)
