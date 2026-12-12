"""Queue conversion should honor clocks the regular SRT reader recognizes."""

from core import convert
from core.integrations import otranscribe
from tests.core.test_otranscribe_save_safety import integration  # noqa: F401


def test_edited_subtitle_clocks_survive_queue_export(integration):
    api, task, source, _, _, errors = integration
    source.write_text(
        "1\n00:00:01,500 --> 00:00:02,000\nFirst\n\n"
        "2\n00:00:03 --> 00:00:04\nSecond\n\n"
        "3\n00:00:05,5 --> 00:00:06,0\nThird\n\n"
        "4\n00:00:07.1239 --> 00:00:08\nFourth\n\n"
        "5\n00:09 --> 00:10.2\nFifth\n\n",
        encoding="utf-8",
    )
    expected = [(row["start"], row["text"]) for row in convert.parse_to_segments(str(source))]
    assert expected == [(1.5, "First"), (3.0, "Second"), (5.5, "Third"), (7.123, "Fourth"), (9, "Fifth")]
    api.export_task_to_otr(task)
    assert not errors
    exported = otranscribe.otr_to_segments(str(source.with_suffix(".otr")))
    assert [(row["start"], row["text"]) for row in exported] == expected
