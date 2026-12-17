"""Keep copied README links pointing only to published translations."""
from pathlib import Path


def test_readme_redirects_match_repository_files():
    root = Path(__file__).resolve().parents[1]
    base = "https://github.com/Milomilo777/whisper-transcriber-suite/blob/master"
    files = [root / "README.md", *(root / "docs/i18n").glob("README.*.md")]
    expected = sorted(
        [f"/{p.name}", f"{base}/{p.relative_to(root).as_posix()}", "301"] for p in files
    )
    rules = (root / "site/_redirects").read_text(encoding="utf-8").splitlines()
    assert sorted(line.split() for line in rules if line.strip() and not line.startswith("#")) == expected
