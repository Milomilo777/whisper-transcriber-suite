import pytest
from core import subtitle_sync as sync


@pytest.mark.parametrize("text", ["[Music]", "<i>[ Applause ]</i>", "[silence]", "[LAUGHTER]", "♪ ♫"])
def test_pure(text):
    assert sync.sound_label(text)


@pytest.mark.parametrize("text", ["[music] می‌گوید", "[music]中文", "♪ Lyrics", "[موسیقی]", "[music", "(music)",
                                  "[music]\n", "[music]\nไทย", "[[music]]", "[أحمد]", "[music] Việt", "[Bob]"])
def test_keep(text):
    assert not sync.sound_label(text)

def test_scoring_copy(monkeypatch):
    from core import recording_speech as speech
    rows = [dict(start=10+i*5,end=11+i*5,text="عربي",style="caption") for i in range(20)]
    rows.append(dict(start=120,end=121,text="[music]",style="sound"))
    refs = [(3,5)]
    def fake(current, *args):
        return sync.Fit(1, 2 if len(current.spans)==20 else 2.3)
    monkeypatch.setattr(sync, "fit_speech", fake)
    assert speech.match(rows, refs) is None
    monkeypatch.setattr(sync, "fit_speech", lambda current,*args: sync.Fit(1, 2) if len(current.spans)==20 else None)
    result = speech.match(rows, refs).apply(rows)
    assert len(result) == 21 and result[-1] == dict(rows[-1],start=122,end=123)
    assert rows[-1]["start"] == 120

def test_line_boundary():
    assert not sync.sound_label("[music]\u2028")
