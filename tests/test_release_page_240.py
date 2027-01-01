"""Historical release notes and current website checks."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from tools import check_release_page as release_checks

from tools.check_release_page import LANGUAGES, ROOT, animation_timing, check_features_page, check_mac_script, check_page, check_svg

BASELINE = json.loads((ROOT / "tests/fixtures/promo-release-timing-2.3.1.json").read_text())
# Current loop length of docs/img/promo-release.svg: the same play timeline as the 36-second
# version, with the end hold lengthened to 45 seconds so the README banners do not all stop
# at the same moment.
CYCLE = 59.5714


def test_promo_timing_and_resources():
    svg = (ROOT / "docs/img/promo-release.svg").read_text(encoding="utf-8")
    check_svg(svg, BASELINE)
    assert animation_timing(svg)["cycle"] == CYCLE
    assert "Subtitle line breaks · 2.6" in svg and "Keeps computer awake" in svg


def test_shortened_real_hold_is_rejected():
    svg = (ROOT / "docs/img/promo-release.svg").read_text(encoding="utf-8")
    # The first visibility hold is 0..6.1871% of the cycle (3.69 seconds).
    # Shorten that hold alone to 0..1% while keeping the cycle intact.
    pattern = r"(@keyframes bar1Vis \{.*?)(6\.1871%)(.*?\})"
    damaged, count = re.subn(pattern, r"\g<1>1%\g<3>", svg, count=1)
    assert count == 1
    assert animation_timing(damaged)["cycle"] == CYCLE
    with pytest.raises(AssertionError, match="shortened hold: bar1Vis/opacity"):
        check_svg(damaged, BASELINE)


@pytest.mark.parametrize("lang", LANGUAGES)
def test_language_release_block_and_links(lang):
    relative = Path("index.html") if lang == "en" else Path(lang) / "index.html"
    check_page((ROOT / "site" / relative).read_text(encoding="utf-8"), lang, ROOT / "site", relative)
    relative = relative.parent / "features/index.html"
    check_features_page((ROOT / "site" / relative).read_text(encoding="utf-8"), lang, ROOT / "site", relative)


def test_mac_installer_fetches_the_current_release():
    script = (ROOT / "site/install-mac.sh").read_text(encoding="utf-8")
    check_mac_script(script)
    with pytest.raises(AssertionError, match="wrong Mac installer version"):
        check_mac_script(script.replace("v2.9.0", "v2.5.1"))
    with pytest.raises(AssertionError, match="wrong Mac installer download"):
        check_mac_script(script.replace("/Milomilo777/whisper-transcriber-suite/releases/", "/someone/else/releases/"))


@pytest.mark.parametrize("old, new, message", [
    ("curl -fsSL https://", "curl -fsSL http://", "wrong Mac command: en"),
    ('href="/features/"', 'href="/tour/"', "missing features link: en"),
])
def test_home_page_damage_is_rejected(old, new, message):
    html = (ROOT / "site/index.html").read_text(encoding="utf-8")
    assert old in html
    with pytest.raises(AssertionError, match=message):
        check_page(html.replace(old, new), "en", ROOT / "site", Path("index.html"))


def test_release_history_on_the_home_page_is_rejected():
    html = (ROOT / "site/index.html").read_text(encoding="utf-8")
    anchor = '<a class="history-target" id="whats-new"'
    assert html.count(anchor) == 1
    damaged = html.replace(anchor, '<a class="history-target"').replace(
        "</body>", '<section id="whats-new"><div data-release="2.9.0"></div></section></body>')
    with pytest.raises(AssertionError, match="belongs on the features page: en"):
        check_page(damaged, "en", ROOT / "site", Path("index.html"))


def test_wrong_release_date_is_rejected():
    relative = Path("features/index.html")
    html = (ROOT / "site" / relative).read_text(encoding="utf-8")
    assert html.count('datetime="2027-01-01">2027-01-01<') == 1
    with pytest.raises(AssertionError, match="wrong release date: en"):
        check_features_page(html.replace('datetime="2027-01-01">2027-01-01<', 'datetime="2027-01-01">2026-12-01<'),
                            "en", ROOT / "site", relative)


def test_english_features_page_has_full_release_history():
    html = (ROOT / "site/features/index.html").read_text(encoding="utf-8")
    section = html.split('id="whats-new"', 1)[1].split('</section>', 1)[0]
    assert 'aria-labelledby="growth"' in section
    assert "i18n:en-only" not in section and "i18n:localized" not in section
    assert "new-tag" not in section and "eyebrow" not in section
    visible = re.sub(r"<!--.*?-->", "", section, flags=re.S)
    current, history = re.split(r"</div>\s*</div>", visible.split('<div data-release="2.9.0">', 1)[1], maxsplit=1)
    assert '<h2 id="new-title">What\'s new in 2.9. <span class="h2-soft">' in current
    assert current.count('<article class="new-card"') == 10
    assert '<h2 id="previous-release-title">What\'s new in 2.8.' in history
    assert '<h2 id="release-history-title">What\'s new in 2.3.' in history
    assert "more than 60 bugs fixed" in history.split("What's new in 2.5.", 1)[1].split('<div class="new-grid"', 1)[0]
    assert "more than 107 bugs fixed.</p>" in history
    for minor, subtitle in {
        4: "Save your settings and check your subtitles.",
        2: "Simpler choices and models for your language.",
        1: "The app in your language.",
        0: "Follow the progress and share the result.",
    }.items():
        assert f'What\'s new in 2.{minor}. <span class="h2-soft">{subtitle}</span>' in history
    blocks = re.findall(
        r'<h2[^>]*>What\'s new in (2\.\d)\. <span class="h2-soft">[^<]+</span></h2>'
        r'\s*<time class="release-date"[^>]*datetime="([\d-]{10})">\2</time>'
        r'\s*(?:<p class="section-lede">[^<]+</p>\s*)?</header>\s*'
        r'<div class="new-grid"[^>]*>(.*?)</div>', visible, re.S)
    # The page adds one heading for the whole history and one for the 1.x list.
    assert visible.count("<h2") - 2 == visible.count('class="new-grid"') == len(blocks) == 10
    assert visible.count("<article") == 75
    for (version, _date, grid), minor, count in zip(blocks, range(9, -1, -1), (10, 10, 8, 8, 8, 4, 7, 8, 4, 8)):
        assert version == f"2.{minor}"
        cards = re.findall(r'<article class="new-card(?: sr)?"[^>]*>(.*?)</article>', grid, re.S)
        assert len(cards) == count
        shot = r'(?:<figure class="new-shot">.*?</figure>\s*)?' if minor == 0 else ""
        for card in cards:
            assert re.fullmatch(r'\s*<h3>[^<]+</h3>\s*<p>.+?</p>\s*' + shot, card, re.S)


@pytest.mark.parametrize("hidden", ["<!-- {} -->", "<script>/* {} */</script>"])
def test_english_release_heading_cannot_be_replaced_by_hidden_markup(hidden):
    relative = Path("features/index.html")
    html = (ROOT / "site" / relative).read_text(encoding="utf-8")
    title = re.search(r'<h2 id="new-title">What\'s new in 2\.9\..*?</h2>', html)[0]
    damaged = html.replace(title, '<h2 id="new-title">Release details</h2>', 1)
    damaged = damaged.replace("</body>", hidden.format(title) + "</body>")
    with pytest.raises(AssertionError, match="wrong release heading: en"):
        check_features_page(damaged, "en", ROOT / "site", relative)


def test_missing_one_feature_is_rejected():
    relative = Path("fil/features/index.html")
    html = (ROOT / "site" / relative).read_text(encoding="utf-8")
    damaged, count = re.subn(r'<article[^>]*data-release-feature="faster-on-apple-silicon"[^>]*>.*?</article>', "", html, count=1, flags=re.S)
    assert count == 1
    assert 'data-release-feature="dictate-into-other-programs"' in damaged
    assert 'data-release-feature="translate-subtitles-offline"' in damaged
    with pytest.raises(AssertionError, match=r"missing 2\.9\.0 feature block: fil"):
        check_features_page(damaged, "fil", ROOT / "site", relative)


def test_second_animation_shortening_is_rejected():
    svg = (ROOT / "docs/img/promo-release.svg").read_text(encoding="utf-8")
    damaged = svg.replace(f"quoteScale {CYCLE}s", "quoteScale 0.1s", 1)
    assert damaged != svg and f"quoteVis {CYCLE}s" in damaged
    with pytest.raises(AssertionError, match="inconsistent animation cycles"):
        check_svg(damaged, BASELINE)


def test_feature_outside_release_section_is_rejected():
    relative = Path("features/index.html")
    html = (ROOT / "site" / relative).read_text(encoding="utf-8")
    article = re.search(r'<article[^>]*data-release-feature="faster-on-apple-silicon"[^>]*>.*?</article>', html, re.S)[0]
    damaged = html.replace(article, "", 1).replace("</body>", article + "</body>")
    with pytest.raises(AssertionError, match="feature outside release section"):
        check_features_page(damaged, "en", ROOT / "site", relative)


def test_release_block_in_wrong_section_is_rejected():
    relative = Path("features/index.html")
    html = (ROOT / "site" / relative).read_text(encoding="utf-8")
    block = re.search(r'<div data-release="2\.9\.0">.*?</div>\s*</div>', html, re.S)[0]
    damaged = html.replace(block, "", 1).replace("</body>", block + "</body>")
    with pytest.raises(AssertionError, match="release block outside whats-new section"):
        check_features_page(damaged, "en", ROOT / "site", relative)


def test_public_artifact_rows_have_sizes_and_numbered_fixes():
    notes = (ROOT / "docs/releases/2.4.0.md").read_text(encoding="utf-8")
    assert "Released 2026-11-15" in notes
    release_checks.check_release_artifacts(notes)
    assert "## 🐞 More than 33 bugs fixed" in notes


@pytest.mark.parametrize("row", range(4))
def test_artifact_row_with_extra_build_metadata_is_rejected(row):
    notes = (ROOT / "docs/releases/2.4.0.md").read_text(encoding="utf-8")
    lines = notes.splitlines()
    indices = [i for i, text in enumerate(lines) if text.startswith("| [")]
    lines[indices[row]] += " extra |"
    with pytest.raises(AssertionError, match="file, platform and size only"):
        release_checks.check_release_artifacts("\n".join(lines))


def test_machine_readable_release_facts():
    facts = json.loads((ROOT / "site/facts.json").read_text(encoding="utf-8"))
    assert facts["version"] == "v2.9.0"
    assert facts["release_status"] == "published"
    assert facts["released"] == "2027-01-01"
    assert facts["release_features"] == release_checks.FEATURES
    assert {
        f"size-{name}": f"{round(row['bytes'] / 1048576)} MB"
        for name, row in facts["files"].items()
    } == release_checks.SITE_SIZES
    assert set(facts["website_languages"]) == set(LANGUAGES)
    for name in ("llms.txt", "llms-full.txt"):
        text = (ROOT / "site" / name).read_text(encoding="utf-8")
        summary = text.split("# Full text", 1)[0]
        assert "2.9.0" in summary and "Unpublished draft" not in summary
        assert "v2.3.1" not in summary
    ET = __import__("xml.etree.ElementTree", fromlist=["ElementTree"])
    ET.parse(ROOT / "site/sitemap.xml")


def test_latest_release_summary_has_no_stale_draft():
    full = (ROOT / "site/llms-full.txt").read_text(encoding="utf-8")
    assert "## Version 2.9.0" in full
    assert "Prepared for 2.4.0 (unpublished)" not in full
    assert "This candidate has not been published" not in full


def test_stale_second_version_marker_is_rejected():
    relative = Path("index.html")
    html = (ROOT / "site" / relative).read_text(encoding="utf-8")
    marker = '<span data-auto="version">v2.9.0</span>'
    head, sep, tail = html.rpartition(marker)
    assert sep and marker in head
    damaged = head + sep.replace("2.9.0", "2.5.1") + tail
    with pytest.raises(AssertionError, match="unverified version: en"):
        check_page(damaged, "en", ROOT / "site", relative)


def test_readiness_document_records_publication_checks():
    assert not (ROOT / "RELEASE-PAGE-READY.md").exists()
    text = (ROOT / "docs/RELEASE_READINESS_2.4.0.md").read_text(encoding="utf-8")
    assert "[published release notes](releases/2.4.0.md)" in text
    assert "PUBLICATION METADATA / ARTIFACTS VERIFIED" in text
    assert "Persian interface" in text
    assert "Persian approval is OPEN" not in text
    assert "verification digests belong in private local records" in text


def test_cli_accepts_original_svg_baseline(tmp_path):
    original = tmp_path / "old.svg"
    original.write_text((ROOT / "docs/img/promo-release.svg").read_text(encoding="utf-8").replace(f"{CYCLE}s", "33.6s"), encoding="utf-8")
    result = subprocess.run([sys.executable, str(ROOT / "tools/check_release_page.py"),
                             "--root", str(ROOT), "--baseline-svg", str(original)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "320 holds" in result.stdout and "42 language home pages" in result.stdout


def test_release_page_cli_refuses_optimized_python():
    # The checks are assert statements; python -O strips them, so the tool must
    # refuse to run rather than print a false PASS.
    result = subprocess.run([sys.executable, "-O", str(ROOT / "tools/check_release_page.py"),
                             "--root", str(ROOT)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode != 0, "release-page checks passed with their asserts optimized away"
    assert "PASS" not in result.stdout


@pytest.mark.parametrize("heading", [
    '2.9.0',
    'What\'s new in 2.9. <span class="h2-soft">From recording to final subtitles.</span>',
    'Neu in 2.8. <span class="h2-soft">Text</span>',
    'Neu in 12.9. <span class="h2-soft">Text</span>',
])
def test_translated_release_heading_needs_its_own_text_and_version(heading):
    html = (ROOT / "site/de/features/index.html").read_text(encoding="utf-8")
    title = re.search(r'<h2 id="new-title">.*?</h2>', html)[0]
    damaged = html.replace(title, f'<h2 id="new-title">{heading}</h2>', 1)
    with pytest.raises(AssertionError, match="wrong release heading: de"):
        check_features_page(damaged, "de", ROOT / "site", Path("de/features/index.html"))
