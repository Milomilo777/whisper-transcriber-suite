"""The public example must play the same recording as the downloadable transcript."""
import html
import json
import re
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

from core.integrations.otranscribe import _parse_srt

SITE = Path(__file__).resolve().parents[1] / "site"
EXAMPLE = SITE / "example"


def test_example_links():
    home = (SITE / "index.html").read_text(encoding="utf-8")
    assert home.count('href="/example/">See a finished example</a>') == 1
    assert 'href="/tour/"' in home
    headers = (SITE / "_headers").read_text(encoding="utf-8")
    policy = headers.split("\n/example/*\n")[1].split("\n\n")[0]
    assert "media-src 'self' blob:" in policy
    for name in ("sitemap.xml", "llms.txt"):
        assert "https://whisper-transcriber-suite.com/example/" in (SITE / name).read_text(encoding="utf-8")


def test_example_exports():
    page = (EXAMPLE / "index.html").read_text(encoding="utf-8")
    assert '<audio controls preload="none" src="color.mp3"' in page
    assert '<script src="player.js" defer></script>' in page
    assert (EXAMPLE / "player.js").stat().st_size > 0
    for ext in ("mp3", "srt", "docx", "html"):
        assert f'href="color.{ext}" download="color.{ext}"' in page
        assert (EXAMPLE / f"color.{ext}").stat().st_size > 0
    assert (EXAMPLE / "color.mp3").stat().st_size <= 1_500_000
    export = (EXAMPLE / "color.html").read_text(encoding="utf-8")
    assert 'src="color.mp3"' in export
    cues = list(_parse_srt((EXAMPLE / "color.srt").read_text(encoding="utf-8")))
    cues = [(round(s, 3), round(e, 3), text) for s, e, text in cues]  # SRT milliseconds
    lines = re.findall(r'<span class="txt" dir="\w+">(.*?)</span>', export)
    assert len(cues) > 1
    assert [html.unescape(line) for line in lines] == [cue[2] for cue in cues]
    data = re.search(r'id="wts-data">(.*?)</script>', export)
    assert data
    timings = json.loads(data[1])["segments"]
    buttons = re.findall(r'data-start="([\d.]+)" data-end="([\d.]+)"><span>.*?</span>(.*?)</button>', page)
    assert [(float(s), float(e), html.unescape(t)) for s, e, t in buttons] == cues
    assert [(s, e) for s, e, _ in timings] == [(s, e) for s, e, _ in cues]

    with ZipFile(EXAMPLE / "color.docx") as docx:
        root = ElementTree.fromstring(docx.read("word/document.xml"))
    paragraphs = ["".join(p.itertext()) for p in root.findall(".//{*}p")]
    assert paragraphs[0] == "color.mp3"
    assert [p.partition("]")[2].strip() for p in paragraphs[2:]] == [cue[2] for cue in cues]
