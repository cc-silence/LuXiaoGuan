"""Registry of supported cracker tools and desktop path resolution."""
from dataclasses import dataclass
import ctypes
from pathlib import Path
import sys


@dataclass(frozen=True)
class CrackerAppSpec:
    """Metadata for a GitHub-hosted cracker tool."""

    key: str
    display_name: str
    owner: str
    repo: str
    repo_url: str
    position: str


CRACKER_APPS = (
    CrackerAppSpec(
        key="wifi_cracker",
        display_name="WifiCracker",
        owner="wydev000",
        repo="WifiCracker",
        repo_url="https://github.com/wydev000/WifiCracker",
        position="left",
    ),
    CrackerAppSpec(
        key="wikey",
        display_name="WiKey\u8dd1\u5305\u5de5\u5177",
        owner="cc-silence",
        repo="WiKey-Releases",
        repo_url="https://github.com/cc-silence/WiKey-Releases",
        position="right",
    ),
)


def get_cracker_app(key: str) -> CrackerAppSpec | None:
    for spec in CRACKER_APPS:
        if spec.key == key:
            return spec
    return None


def user_desktop_dir() -> Path:
    """Return the user's Desktop directory, falling back to home if unavailable."""
    if sys.platform == "win32":
        try:
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(0, 0x0010, 0, 0, buf) == 0 and buf.value:
                candidate = Path(buf.value)
                if candidate.is_dir():
                    return candidate
        except Exception:
            pass
    desktop = Path.home() / "Desktop"
    if desktop.is_dir():
        return desktop
    return Path.home()
