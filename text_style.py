"""House style for text Kinn shows: no em dash (U+2014). Twin of stripEmDashes in web/templates/search_match.py."""
import re

_DASH = "\u2014"
_RULES = (
    (re.compile(r"([.!?])\s*\u2014\s*"), r"\1 "),                             # "soil.\u2014Farmers" -> "soil. Farmers"
    (re.compile(r"\s*\u2014\s*([^\u2014.;:]+?)\s*\u2014\s*"), r", \1, "),  # paired dashes within one clause
    (re.compile(r"\s*\u2014\s*"), ", "),                                  # any remaining dash
    (re.compile(r"\s*,(?:\s*,)+"), ","),                                  # double comma
    (re.compile(r"\s+,"), ","),                                           # never a space before a comma
    (re.compile(r",\s*([.!?;:])"), r"\1"),                                # ", ." -> "."
    (re.compile(r"^\s*,\s*"), ""),                                        # leading comma
    (re.compile(r",\s*$"), ""),                                           # trailing comma
)


def strip_em_dashes(text):
    """Em dashes -> commas. Text without one (and non-strings) is returned unchanged, so this is idempotent."""
    if not isinstance(text, str) or _DASH not in text:
        return text
    for rule, repl in _RULES:
        text = rule.sub(repl, text)
    return text
