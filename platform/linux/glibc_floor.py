"""Check the ELF files of an extracted AppImage: which glibc each one needs, and that no library is
in it that must come from the desktop (host_libraries.txt)."""
from pathlib import Path
import os
import re
import subprocess
import sys


HOST_LIBRARIES = frozenset(
    line for line in Path(__file__).with_name("host_libraries.txt").read_text(encoding="utf-8").splitlines()
    if line and not line.startswith("#"))


def audit(root):
    bundled = sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.name in HOST_LIBRARIES)
    if bundled:
        raise SystemExit(f"These libraries must come from the desktop, not from the image: {bundled}")
    highest = (0,)
    count = 0
    print("glibc\tpath")
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                continue
        count += 1
        info = subprocess.check_output(["readelf", "-WV", str(path)], text=True, env={**os.environ, "LC_ALL": "C"})
        needs = info.partition("Version needs section")[2]
        versions = re.findall(r"Name: GLIBC_([0-9.]+)", needs)
        floor = max((tuple(map(int, v.split("."))) for v in versions), default=(0,))
        highest = max(highest, floor)
        print(".".join(map(str, floor)) if versions else "-", path, sep="\t")
    if highest == (0,) or highest > (2, 35):
        raise SystemExit(f"Expected ELF files compatible with glibc 2.35, found {count}, maximum {highest}")


if __name__ == "__main__":
    audit(Path(sys.argv[1]))
