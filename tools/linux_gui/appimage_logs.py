"""Reject silent failures in finished-image runs, including rotated worker logs."""
from pathlib import Path
import re
import sys


def check_logs(root: Path, *containers: Path) -> None:
    logs = root / "app-logs"
    files = [root / "gui.log", root / "cli.log", *containers, *sorted(logs.rglob("*.log*"))]
    problems = []
    for pattern in ("app.log", "worker-*.log"):
        if not any(p.is_file() and p.stat().st_size for p in logs.glob(pattern)):
            problems.append(f"missing or empty {pattern}")
    for path in files:
        with path.open(encoding="utf8", errors="replace") as stream:
            for number, line in enumerate(stream, 1):
                if re.search(r"Traceback|\bERROR\b", line):
                    problems.append(f"{path.name}:{number} {line.strip()[:180]}")
    if problems:
        raise RuntimeError("AppImage smoke log failures:\n" + "\n".join(problems))
    print(f"Checked {len(files)} logs for Traceback and ERROR")


if __name__ == "__main__":
    check_logs(*(Path(arg) for arg in sys.argv[1:]))
