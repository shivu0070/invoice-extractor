"""A highlight on the wrong figure is worse than none."""
import pymupdf

from webapp.results import locate


def boxes(words, row):
    page = pymupdf.open().new_page(width=400, height=400)
    for x, text in words:
        page.insert_text((x, 100), text, fontsize=10)
    return [b and round(b[0] * 400) for b in locate(page, [row], {})["cells"][0]]


def test_a_price_is_not_found_inside_the_quantity():
    assert boxes([(20, "Oil"), (100, "1.00 L"), (200, "1.00"), (300, "0.90")],
                 ["Oil", "1.00 L", "1.00", "0.90"]) == [20, 100, 200, 300]


def test_equal_figures_take_their_places_left_to_right():
    assert boxes([(20, "Cam"), (100, "1"), (200, "720"), (300, "720")],
                 ["Cam", "1", "720", "720"]) == [20, 100, 200, 300]


def test_a_value_that_is_not_printed_has_no_box():
    assert boxes([(20, "Cam"), (100, "720")], ["Cam", "999"]) == [20, None]
