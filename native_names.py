"""Shared safeguards and variants for native-script startup names."""

import unicodedata


# Exact generic labels are excluded conservatively: a compound name containing one
# of these forms can still be a real brand (for example, a name ending in 科技).
def _canonical(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return "".join(
        char for char in value
        if unicodedata.category(char).startswith(("L", "N"))
        and "LATIN" not in unicodedata.name(char, "")
    )


_GENERIC_NATIVE_NAMES = (
    # Japanese legal/entity and generic startup forms.
    "株式会社", "有限会社", "合同会社", "スタートアップ",
    # Chinese legal/entity and category forms (simplified and traditional).
    "公司", "有限公司", "企业", "企業", "科技", "人工智能", "有限责任公司", "有限責任公司",
    "有限责任企业", "有限責任企業",
    # Korean entity/category and startup forms.
    "스타트업", "기업", "회사", "인공지능", "대학교",
)
GENERIC_NATIVE_NAMES = frozenset(_canonical(value) for value in _GENERIC_NATIVE_NAMES)

# Longest first so 有限责任公司 is removed as one suffix, never as 公司 first.
LEGAL_NATIVE_SUFFIXES = (
    "有限责任公司", "有限責任公司", "株式会社", "有限会社", "合同会社", "有限公司",
    "有限责任企业", "有限責任企業", "公司", "企业", "企業", "회사", "기업",
)


def compact_native(value: str | None) -> str:
    """Return the comparable, compact non-Latin form of a native name."""
    if not isinstance(value, str):
        return ""
    return _canonical(value)


def is_generic_native_compact(value: str) -> bool:
    """Whether an already compact native-script key is generic on its own."""
    return compact_native(value) in GENERIC_NATIVE_NAMES


def native_name_variants(value: str | None) -> tuple[str, ...]:
    """Safe exact keys for a stored native name.

    The complete name is retained when it is specific. A second key is added only
    when one known legal suffix is at the very end and the remaining native name is
    at least three characters and is not itself generic. This deliberately does not
    strip legal words in the middle or arbitrary trailing words.
    """
    full = compact_native(value)
    if len(full) < 3 or is_generic_native_compact(full):
        return ()
    variants = [full]
    for suffix in LEGAL_NATIVE_SUFFIXES:
        suffix = compact_native(suffix)
        if not full.endswith(suffix):
            continue
        prefix = full[:-len(suffix)]
        if len(prefix) >= 3 and not is_generic_native_compact(prefix):
            variants.append(prefix)
        break
    return tuple(dict.fromkeys(variants))


def different_company(old, new):
    """Do two successive names of one fiche name different companies ("Bigcorp" -> "Tinyco"), rather than two
    spellings of one ("Brava" -> "Brava Security", "カミナシ" -> "Kaminashi")?"""
    if not old or not new or not (old.isascii() and new.isascii()):
        return False      # shortcut: accented names never count as different, compare transliterations if one is missed
    a, b = ("".join(c for c in n.casefold() if c.isalnum()) for n in (old, new))
    return bool(a and b) and a not in b and b not in a
