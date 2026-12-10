"""Sync RouterManager_python to WSL native ext4 disk, build Linux release, and copy ZIP back."""
import argparse
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time


EXCLUDES = (
    "dist",
    "__pycache__",
    "*.pyc",
    ".venv",
    ".venv-*",
    "config",
    "RouterManagerData",
    ".split-backup",
    "build",
    ".routermanager-linux-build-root",
    "zig-linux-x86_64-0.13.0",
    "bin/router_terminal/libroutermanager_terminal.so",
    "bin/router_terminal/libroutermanager_terminal.json",
)


def _to_wsl_path(win_path: Path) -> str:
    resolved = win_path.resolve()
    drive = resolved.drive.rstrip(":").lower()
    rest = resolved.as_posix().split(":", 1)[-1].lstrip("/")
    return f"/mnt/{drive}/{rest}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Fast Linux release build for RouterManager via WSL native ext4 disk")
    parser.add_argument("--distro", default="RouterManager-Debian12", help="WSL distro name")
    parser.add_argument("--workdir", default="~/routermanager-build-review-20261209", help="Reusable native WSL build root")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"(?:~/[A-Za-z0-9_./-]+|/[A-Za-z0-9_./-]+)", args.workdir):
        parser.error("--workdir must be a simple home-relative or absolute Linux path")
    if ".." in Path(args.workdir.replace("~/", "home/")).parts:
        parser.error("--workdir cannot contain parent traversal")

    project_dir = Path(__file__).resolve().parent.parent
    wsl_src = _to_wsl_path(project_dir)
    wsl_dst = f"{args.workdir.rstrip('/')}/RouterManager_python"
    owner_marker = ".routermanager-linux-build-root"
    excludes = " ".join(f"--exclude={shlex.quote(item)}" for item in EXCLUDES)

    script = (
        f"set -e\n"
        f"mkdir -p {wsl_dst}\n"
        f"marker={wsl_dst}/{owner_marker}\n"
        f"if [ -e \"$marker\" ]; then\n"
        f"  [ \"$(cat \"$marker\")\" = 'RouterManager Linux build staging v1' ] || {{ echo 'Invalid build staging marker' >&2; exit 2; }}\n"
        f"elif [ -z \"$(find {wsl_dst} -mindepth 1 -maxdepth 1 -print -quit)\" ]; then\n"
        f"  printf '%s\\n' 'RouterManager Linux build staging v1' > \"$marker\"\n"
        f"else\n"
        f"  echo 'Refusing to sync into an unowned, non-empty WSL directory' >&2; exit 2\n"
        f"fi\n"
        f"command -v rsync >/dev/null 2>&1 || {{ echo 'rsync is required; refusing unsafe fallback sync' >&2; exit 2; }}\n"
        f"rsync -a --delete {excludes} {shlex.quote(wsl_src)}/ {wsl_dst}/\n"
        f"cd {wsl_dst}\n"
        f"PY=$(awk -F '\"' '$2 == \"executable\" {{print $4; exit}}' build/debian12/python-runtime/current.json)\n"
        f"\"$PY\" scripts/build_linux_release.py --build\n"
        f"latest=$(find build/debian12/releases -maxdepth 2 -type f -name '*_linux-x64_*.zip' -printf '%T@ %p\\n' 2>/dev/null | sort -nr | head -n 1 | cut -d' ' -f2-)\n"
        f"if [ -n \"$latest\" ]; then\n"
        f"  mkdir -p {shlex.quote(wsl_src)}/dist\n"
        f"  cp -f \"$latest\" {shlex.quote(wsl_src)}/dist/\n"
        f"  echo \"COPIED_BACK: $(basename \"$latest\")\"\n"
        f"fi\n"
    )

    started = time.monotonic()
    print(f"[RouterManager WSL Fast Build] distro={args.distro}, src={wsl_src}")
    # PowerShell/Windows text pipes may translate LF to CRLF. Bash receives
    # the build script through stdin, so send bytes to preserve Unix endings.
    proc = subprocess.run(["wsl.exe", "-d", args.distro, "--exec", "bash", "-s"],
                          input=script.encode("utf-8"))
    elapsed = time.monotonic() - started
    if proc.returncode != 0:
        print(f"[RouterManager WSL Fast Build] Failed (exit {proc.returncode}) after {elapsed:.1f}s", file=sys.stderr)
        return proc.returncode
    print(f"[RouterManager WSL Fast Build] Done in {elapsed:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
