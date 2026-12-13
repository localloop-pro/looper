"""Search messages never contain two spaces in a row (#269)."""
import pytest

from routes.search import _message


class _R:
    review_count = 1
    distance_km = None


@pytest.mark.parametrize("category", [None, "", " ", "   ", "hair ", " hair "])
@pytest.mark.parametrize("count", [0, 1, 2])
def test_no_double_spaces(category, count):
    msg = _message("hair", category, [_R()] * count, 5.0, None)
    assert "  " not in msg, repr(msg)


def test_real_category_is_kept():
    assert "only hair match" in _message("q", "hair", [_R()], 5.0, None)
    assert "2 hair options" in _message("q", "hair", [_R(), _R()], 5.0, None)
