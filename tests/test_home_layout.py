"""Home layout on desktop (2026-10-23): the page uses the screen width and the header folds into the ☰ menu
before its controls can crush the startup counter."""
import re

from web.templates.search import SEARCH_HTML
from web.templates.tour import HOME_TOUR_JS


def _media_max_widths(html: str) -> set[int]:
    return {int(w) for w in re.findall(r"@media \(max-width: (\d+)px\)", html)}


def test_home_content_is_no_longer_capped_at_980px():
    assert "max-width: 980px" not in SEARCH_HTML
    assert "#page { width: 100%; max-width: 1680px;" in SEARCH_HTML


def test_header_controls_fold_into_the_menu_below_1040px():
    block = SEARCH_HTML.split("@media (max-width: 1040px) {", 1)[1].split("\n    }", 1)[0]
    assert "#nav-actions { display: none; }" in block
    assert "#menu-wrap { display: block; }" in block
    assert 1040 in _media_max_widths(SEARCH_HTML)


def test_tour_uses_the_same_breakpoint_as_the_menu():
    m = re.search(r'tourNarrow = \(\) => window\.matchMedia\("\(max-width: (\d+)px\)"\)', HOME_TOUR_JS)
    assert m and int(m.group(1)) == 1040
