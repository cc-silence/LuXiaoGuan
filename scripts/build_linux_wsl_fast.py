"""Sync RouterManager_python to WSL native ext4 disk, build Linux release, and copy ZIP back."""
import argparse
from pathlib import Path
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
    "build/debian12/release-output",
)


def _to_wsl_path(win_path: Path) -> str:
    resolved = win_path.resolve()
    drive = resolved.drive.rstrip(":").lower()
    rest = resolved.as_posix().split(":", 1)[-1].lstrip("/")
    return f"/mnt/{drive}/{rest}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Fast Linux release build for RouterManager via WSL native ext4 disk")
    parser.add_argument("--distro", default="RouterManager-Debian12", help="WSL distro name")
    parser.add_argument("--workdir", default="~/routermanager-build", help="Native WSL build root")
    args = parser.parse_args(argv)

    project_dir = Path(__file__).resolve().parent.parent
    wsl_src = _to_wsl_path(project_dir)
    wsl_dst = f"{args.workdir.rstrip('/')}/RouterManager_python"
    excludes = " ".join(f"--exclude={shlex.quote(item)}" for item in EXCLUDES)

    script = (
        f"set -e\n"
        f"mkdir -p {wsl_dst}\n"
        f"if command -v rsync >/dev/null 2>&1; then\n"
        f"  rsync -a --delete {excludes} {shlex.quote(wsl_src)}/ {wsl_dst}/\n"
        f"else\n"
        f"  rm -rf {wsl_dst}/*\n"
        f"  tar -C {shlex.quote(wsl_src)} {excludes} -cf - . | tar -C {wsl_dst} -xf -\n"
        f"fi\n"
        f"cd {wsl_dst}\n"
        f"PY=$(python3 -c \"import json; print(json.load(open('build/debian12/python-runtime/current.json'))['executable'])\")\n"
        f"\"$PY\" scripts/build_linux_release.py\n"
        f"latest=$(ls -t dist/*.zip build/debian12/release-output/*.zip 2>/dev/null | head -n 1)\n"
        f"if [ -n \"$latest\" ]; then\n"
        f"  mkdir -p {shlex.quote(wsl_src)}/dist\n"
        f"  cp -f \"$latest\" {shlex.quote(wsl_src)}/dist/\n"
        f"  echo \"COPIED_BACK: $(basename \"$latest\")\"\n"
        f"fi\n"
        f"rm -rf dist build/debian12/release-output\n"
    )

    started = time.monotonic()
    print(f"[RouterManager WSL Fast Build] distro={args.distro}, src={wsl_src}")
    proc = subprocess.run(["wsl", "-d", args.distro, "--", "bash", "-lc", script])
    elapsed = time.monotonic() - started
    if proc.returncode != 0:
        print(f"[RouterManager WSL Fast Build] Failed (exit {proc.returncode}) after {elapsed:.1f}s", file=sys.stderr)
        return proc.returncode
    print(f"[RouterManager WSL Fast Build] Done in {elapsed:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
