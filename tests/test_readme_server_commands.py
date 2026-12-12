"""Parse the README examples without starting a server."""
from pathlib import Path

import pytest

import gui

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("lan", [False, True])
def test_readme_server_commands_parse_as_pasted(lan):
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    api = readme.split("### The API", 1)[1].split("\n## ", 1)[0]
    examples = [line for line in api.splitlines() if line.startswith("python gui.py serve")]
    line = next(line for line in examples if ("--lan" in line) == lan)
    # In cmd, REM starts its own command. Inline words reach the program.
    cli, paths = gui._split_launch_args(line.split()[2:])
    args = gui._build_argparser().parse_args(cli)
    assert args.command == "serve" and args.lan is lan and not paths
