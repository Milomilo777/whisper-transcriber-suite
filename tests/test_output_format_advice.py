"""Compare TSV advice with the registered writer."""
from app.dialogs.advanced import _FORMAT_HELP
from core import writers


def test_tsv_help_does_not_offer_millisecond_values_as_audacity_seconds():
    cue = {"start": 3.4, "end": 6.1, "text": "Interview"}
    tsv = writers.get_writer("tsv")([cue])
    # Audacity's standard label format reads these columns in seconds.
    # https://manual.audacityteam.org/man/importing_and_exporting_labels.html
    start, end, _ = tsv.splitlines()[-1].split("\t")
    if (float(start), float(end)) != (cue["start"], cue["end"]):
        assert "opens directly as an Audacity" not in _FORMAT_HELP["tsv"], tsv
        assert "milliseconds" in _FORMAT_HELP["tsv"]
        assert "remove the header" in _FORMAT_HELP["tsv"]
        assert "divide both times by 1,000" in _FORMAT_HELP["tsv"]
