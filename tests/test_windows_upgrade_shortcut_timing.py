"""An interruption during preparation must leave the old launch points intact."""

from pathlib import Path

import pytest

from tests.test_installer_embed_script import _function, _section


@pytest.mark.parametrize("script", ["installer_embed.iss", "installer.iss"])
def test_preparation_keeps_existing_links_until_upgrade_succeeds(script):
    source = (Path(__file__).resolve().parents[1] / script).read_text(encoding="utf-8")
    code = _section(source, "Code")
    prepare = _function(code, "PrepareToInstall")
    # The direct DeleteFile call has no corresponding restoration step.
    if "DeleteFile(LinkPath)" in _function(code, "CleanupVersionedShortcutFolder"):
        assert "CleanupVersionedShortcuts();" not in prepare
    assert "UpgradingInPlace := True" in prepare
    assert "FinishShortcutUpgrade(CurStep);" in _function(code, "CurStepChanged")
    finish = _function(code, "FinishShortcutUpgrade")
    assert "(CurStep = ssDone) and UpgradingInPlace" in finish
    assert "CleanupVersionedShortcuts();" in finish
