"""Environment for system desktop programs launched by a frozen application."""
import os
import sys
from pathlib import Path


def system_desktop_environment():
    """Restore system library lookup without mutating the running application."""
    environment = dict(os.environ)
    if not getattr(sys, "frozen", False):
        return environment
    original = environment.pop("LD_LIBRARY_PATH_ORIG", None)
    if original:
        environment["LD_LIBRARY_PATH"] = original
    else:
        environment.pop("LD_LIBRARY_PATH", None)
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        root = Path(bundle).resolve()
        for key in ("QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
            if key not in environment:
                continue
            retained = []
            for entry in environment[key].split(os.pathsep):
                if entry and not Path(entry).resolve().is_relative_to(root):
                    retained.append(entry)
            if retained:
                environment[key] = os.pathsep.join(retained)
            else:
                environment.pop(key, None)
    return environment
