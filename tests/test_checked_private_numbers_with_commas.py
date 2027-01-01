"""The check for private details passes over phone and account numbers written in comma groups."""
import pytest

from core import private_text


@pytest.mark.parametrize("number", ["0412 345 678", "0412, 345, 678", "4111, 1111, 1111, 1111", "۰۹۱۲، ۳۴۵، ۶۷۸۹"])
def test_number_is_suggested(number):
    text = f"You can call me on {number} after six."
    review = private_text.Review(text)
    review.hide_all()
    assert number not in review.preview()  # now: the comma groups stay readable
