"""Cover direct repository IDs as well as catalog slugs in the weekly check."""

from core.language_models import LANGUAGE_MODELS
from tests.test_check_model_links import links, make_fetch


def test_weekly_check_reports_unavailable_persian_quick_start_model():
    repo = LANGUAGE_MODELS["fa"].model
    assert links.hf_repos()[repo] == "core/language_models.py"
    assert LANGUAGE_MODELS["zh"].model not in links.hf_repos()
    fetch = make_fetch({links.HF_API + repo: (404, b"")})
    code, lines = links.run(fetch=fetch, sleep=lambda _: None)
    assert code == 1
    assert any(line.startswith("FAIL") and repo in line and "404" in line for line in lines)


def test_weekly_check_covers_pinned_and_published_language_models(tmp_path):
    import json
    import shutil

    repos = links.hf_repos()
    assert {row.hf_repo for row in LANGUAGE_MODELS.values() if row.hf_repo} <= repos.keys()
    for name in ("core/model_manager.py", "core/language_models.py", "site/try/try-worker.js"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(links.ROOT / name, tmp_path / name)
    (tmp_path / "site/app_config.json").write_text(
        json.dumps({"language_models": {"rows": [{"hf_repo": "example/uk-ct2"}]}}), encoding="utf-8")
    assert links.hf_repos(tmp_path)["example/uk-ct2"] == "site/app_config.json"
