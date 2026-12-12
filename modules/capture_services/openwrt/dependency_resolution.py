"""保留版本和候选依赖的受限 IPK 解析，不替换已安装的系统库。"""
import re
from types import MappingProxyType

_REQUIREMENT = re.compile(r'([A-Za-z0-9][A-Za-z0-9+_.-]*)(?:\s*\(\s*(<<|<=|>=|>>|=|<|>)\s*([^()\s]+)\s*\))?')


class UnsatisfiedDependency(ValueError):
    """A valid requirement cannot be supplied without replacing installed packages."""
    def __init__(self, expression):
        self.expression = expression
        super().__init__('依赖缺失或版本条件未满足（不自动替换已有包）：' + expression)


class UnavailablePackage(UnsatisfiedDependency):
    def __init__(self, expression):
        self.expression = expression
        label = ("\u5f53\u524d\u8f6f\u4ef6\u6e90\u672a\u63d0\u4f9b\u6b64\u63d2\u4ef6\uff1a"
                 if expression.startswith("luci-app-") else
                 "\u5f53\u524d\u8f6f\u4ef6\u6e90\u6216\u4f9d\u8d56\u5305\u672a\u63d0\u4f9b\u6b64\u8f6f\u4ef6\u5305\uff1a")
        ValueError.__init__(self, label + expression +
            "\u3002\u672a\u83b7\u53d6\u5230\u5b89\u88c5\u5305\uff0c\u5c1a\u672a\u6267\u884c\u5b89\u88c5\uff1b\u9700\u8981\u4e0e\u5f53\u524d\u56fa\u4ef6\u914d\u5957\u7684\u8f6f\u4ef6\u6e90\u6216\u5b89\u88c5\u5305\u3002")


class KernelModuleRequired(ValueError):
    def __init__(self,name):
        self.expression=name
        super().__init__('\u5185\u6838\u6a21\u5757\u9700\u8981\u5339\u914d\u5f53\u524d\u56fa\u4ef6\u7684\u5185\u6838\u548c\u6784\u5efa\u7248\u672c\uff0c\u672a\u4ece\u901a\u7528\u6e90\u5b89\u88c5\uff1a'+name)


class InstalledPackages(set):
    """保持原集合接口，附加不可变的已装版本快照。"""
    def __init__(self, versions):
        super().__init__(versions)
        self.versions = MappingProxyType(dict(versions))


def resolve_packages(index, wanted, installed, version_check=None, *, allowed_kernel=()):
    """比较版本由路由器自身 opkg 执行；未知版本不猜测满足。"""
    ordered = []
    seen = set(installed)
    versions = getattr(installed, 'versions', {})
    comparison_cache = {}
    # Retain every explicit virtual provider; the index alias keeps only the first.
    providers = {}
    for package in index.values():
        for alias in getattr(package, 'provides', ()):
            alias_match = _REQUIREMENT.fullmatch(alias.strip())
            if alias_match is not None:
                bucket = providers.setdefault(alias_match[1], {})
                bucket.setdefault(package.name, package)

    def satisfies(actual, operator, expected):
        if not operator:
            return True
        if not actual or version_check is None:
            return False
        key = (actual, {'<<':'<','>>':'>'}.get(operator,operator), expected)
        if key not in comparison_cache:
            comparison_cache[key] = version_check(*key)
        return comparison_cache[key]

    def visit(expression, chain):
        options = []
        for raw in expression.split('|'):
            match = _REQUIREMENT.fullmatch(raw.strip())
            if match is None:
                raise ValueError('无法识别依赖条件，未执行安装：' + expression)
            options.append(match.groups())
        candidates = []
        for name, operator, expected in options:
            choices = {}
            if index.get(name) is not None:
                choices[index[name].name] = index[name]
            direct = index.get(name)
            if (not operator or direct is None or direct.name == name
                    or name in getattr(direct, 'provides', ())):
                choices.update(providers.get(name, {}))
            candidates.extend((name, operator, expected, package) for package in choices.values())
        # Reuse a concrete installed/planned provider before considering new ones.
        for name, operator, expected in options:
            if name in installed and satisfies(versions.get(name,''), operator, expected):
                return
        for name, operator, expected, provider in candidates:
            if provider.name in installed:
                if (not operator or name in getattr(provider, "provides", ())):
                    if satisfies(versions.get(provider.name, ""), operator, expected):
                        return
            elif (provider.name in seen
                    and (not operator or provider.name == name
                         or name in getattr(provider, 'provides', ()))
                    and satisfies(provider.version, operator, expected)):
                return
        last_failure = None
        for name, operator, expected, package in candidates:
            if package is None or name in installed or package.name in installed:
                continue
            # OpenWrt opkg compares the real provider version, but only for
            # aliases explicitly declared by the package's official Provides.
            if (operator and package.name != name
                    and name not in getattr(package, "provides", ())):
                continue
            if not satisfies(package.version, operator, expected):
                continue
            canonical = package.name
            if canonical == 'kernel' or canonical.startswith('kmod-'):
                abi=versions.get('kernel','')
                if (canonical!='kmod-tun' or canonical not in allowed_kernel or not abi
                        or tuple(package.depends)!=('kernel (='+abi+')',)):
                    raise KernelModuleRequired(canonical)
            from .package_conflicts import verify_conflicts
            if canonical in chain:
                raise ValueError('依赖存在循环：' + canonical)
            if canonical in seen:
                return
            if len(seen - set(installed)) + len(chain) >= 64:
                raise ValueError('依赖闭包超过上限。')
            checkpoint, previous_seen = len(ordered), seen.copy()
            try:
                verify_conflicts(package,index,seen,versions,satisfies if version_check is not None else None,installed=installed)
                for dependency in package.depends:
                    visit(dependency, chain + (canonical,))
                verify_conflicts(package,index,seen,versions,satisfies if version_check is not None else None,installed=installed)
            except ValueError as exc:
                if len(candidates) == 1:
                    raise
                last_failure = exc
                del ordered[checkpoint:]
                seen.clear()
                seen.update(previous_seen)
                continue
            seen.add(canonical)
            ordered.append(package)
            return
        if last_failure is not None:
            raise last_failure
        if all(name not in index and name not in installed for name,_,_ in options):
            raise UnavailablePackage(expression)
        raise UnsatisfiedDependency(expression)

    for name in wanted:
        visit(name, ())
    return ordered
