"""Smart merchant auto-categorization engine with built-in Indian brands and custom rules."""

from __future__ import annotations

from typing import Mapping


BUILTIN_MERCHANT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Food": (
        "swiggy",
        "zomato",
        "dominos",
        "domino's",
        "pizza hut",
        "mcdonald",
        "kfc",
        "burger king",
        "starbucks",
        "cafe coffee day",
        "chai point",
        "barbeque nation",
        "haldiram",
        "restaurant",
        "cafe",
        "bakery",
        "bistro",
        "eats",
        "biryani",
    ),
    "Groceries": (
        "swiggy instamart",
        "bigbasket",
        "blinkit",
        "zepto",
        "instamart",
        "dmart",
        "d-mart",
        "reliance fresh",
        "reliance smart",
        "more supermarket",
        "spencer",
        "nature's basket",
        "jiomart",
        "grofer",
        "supermarket",
        "kirana",
        "dairy",
        "milk",
        "vegetables",
    ),
    "Fuel": (
        "hpcl",
        "hp petrol",
        "hindustan petroleum",
        "shell",
        "indianoil",
        "indian oil",
        "iocl",
        "bpcl",
        "bharat petroleum",
        "nayara",
        "petrol",
        "diesel",
        "fuel",
        "filling station",
        "ev charging",
        "tata power ez",
    ),
    "Utilities": (
        "bescom",
        "tata power",
        "adani electricity",
        "msedcl",
        "bwssb",
        "airtel",
        "jio",
        "vodafone",
        "vi ",
        "bsnl",
        "act fibernet",
        "hathway",
        "broadband",
        "electricity",
        "water bill",
        "gas bill",
        "indane",
        "bharatgas",
        "hp gas",
        "mahanagar gas",
        "recharge",
        "dth",
        "tata play",
        "fastag",
    ),
    "Shopping": (
        "amazon",
        "flipkart",
        "myntra",
        "ajio",
        "nykaa",
        "meesho",
        "tatacliq",
        "croma",
        "reliance digital",
        "decathlon",
        "ikea",
        "westside",
        "zudio",
        "lifestyle",
        "pantaloons",
        "uniqlo",
        "mall",
    ),
    "Travel": (
        "uber",
        "ola",
        "rapido",
        "namma yatri",
        "irctc",
        "indigo",
        "air india",
        "vistara",
        "akasa",
        "spicejet",
        "makemytrip",
        "goibibo",
        "cleartrip",
        "redbus",
        "metro",
        "bmrc",
        "dmrc",
        "oyo",
        "airbnb",
        "toll",
    ),
    "Medical": (
        "apollo",
        "pharmeasy",
        "1mg",
        "tata 1mg",
        "netmeds",
        "medplus",
        "practo",
        "hospital",
        "clinic",
        "pharmacy",
        "chemist",
        "diagnostics",
        "thyrocare",
        "lal path",
        "dental",
        "medlife",
    ),
    "Entertainment": (
        "bookmyshow",
        "pvr",
        "inox",
        "cinepolis",
        "netflix",
        "spotify",
        "prime video",
        "hotstar",
        "disney",
        "sony liv",
        "zee5",
        "youtube",
        "steam",
        "playstation",
        "gaming",
    ),
}


def auto_categorize_merchant(
    merchant: str,
    raw_text: str = "",
    custom_rules: Mapping[str, str] | None = None,
    available_categories: list[str] | None = None,
) -> str:
    """Infer expense category from merchant name and optional raw SMS/bill text.

    Custom user rules take priority over built-in keyword mappings.
    """
    haystack = f"{merchant or ''} {raw_text or ''}".strip().lower()
    if not haystack:
        return "Others"

    valid_set = set(available_categories) if available_categories else None

    if custom_rules:
        # Sort longest keywords first for more specific matches
        for keyword, category in sorted(
            custom_rules.items(), key=lambda kv: len(kv[0]), reverse=True
        ):
            kw = keyword.strip().lower()
            if kw and kw in haystack:
                if valid_set is None or category in valid_set:
                    return category

    # Check longest built-in keyword first so 'swiggy instamart' beats 'swiggy'
    builtin_pairs = sorted(
        (
            (kw, category)
            for category, keywords in BUILTIN_MERCHANT_KEYWORDS.items()
            if valid_set is None or category in valid_set
            for kw in keywords
        ),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
    for kw, category in builtin_pairs:
        if kw in haystack:
            return category

    return "Others"
