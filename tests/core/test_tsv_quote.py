import csv
from core import convert
from core.writers import tsv


def test_initial_quote():
    for first in ('"می‌روم', '"中文"', '"', 'a"b'):
        data = tsv.write([dict(text=first), dict(start=2, end=3, text="TAIL")])
        assert [r[2] for r in list(csv.reader(data.splitlines(True), dialect="excel-tab"))[1:]] == [first, "TAIL"]
        assert convert._parse_tsv(data, "x.tsv")[0]["text"] == first
        assert data.endswith("2000\t3000\tTAIL\n")
    assert convert._parse_tsv('0\t1000\t"old"', "x.tsv")[0]["text"] == '"old"'
