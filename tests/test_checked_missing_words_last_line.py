""""Check for missing words" never listens to a last line that ends just after the last sample."""
import numpy as np
import pytest

from core import missing_words


class Block:
    def __init__(self, samples):
        self.data, self.samples = samples, len(samples)

    def to_ndarray(self):
        return self.data.reshape(1, -1)


def sound(seconds):
    for _ in range(seconds):
        yield Block(np.ones(16000, np.int16))


@pytest.mark.parametrize("end", [10.0, 10.02])
def test_last_line_is_checked(end):
    rows = [dict(start=0., end=4., text="one"), dict(start=4., end=end, text="the last line")]
    checked = {index for index, *_ in missing_words._pieces(rows, sound(10)) if index is not None}
    assert checked == {0, 1}  # now with 10.02: {0}
