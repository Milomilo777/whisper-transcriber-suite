"""The suite never reaches the live usage-statistics server (tests/conftest.py guard)."""
import urllib.parse
import urllib.request

from core import stats
from core.config import DEFAULT_CONFIG


def test_a_post_to_the_live_stats_host_never_leaves_the_test(monkeypatch):
    seen = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0: seen.append(req.full_url))
    live = str(DEFAULT_CONFIG["stats_url"])
    assert urllib.parse.urlsplit(live).hostname
    stats._post(live, {"model": "x"}, 1.0)
    assert seen == []
    # Control: another https host still goes through the real opener (here the fake urlopen).
    stats._post("https://secure.example/s", {"model": "x"}, 1.0)
    assert seen == ["https://secure.example/s"]
