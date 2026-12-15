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
