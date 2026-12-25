"""Model pricing, for api_call_log.cost_usd (admin dashboard, storage.log_api_call).

Mistral source: https://docs.mistral.ai/inference/pricing, checked 2026-10-20. The
"-latest" aliases used throughout this project currently resolve to the model
families named below; if Mistral repoints an alias to a different generation,
its price can change silently. There is no API to read current pricing at
request time, so this table needs a manual update when that happens.

Jev pricing: $0.042/M input tokens, the rate given for this project's
TypeSafe account (no public pricing page found). Output priced at $0.00 --
no output rate was ever published or confirmed anywhere; Jev's answers are a
handful of tokens (~20-25 observed), so the omission is a rounding error at
worst, not a hidden cost. Keyed on the EXACT versioned model string the API
returns (e.g. "jev-1.13.0", not an alias like "jev-latest" -- TypeSafe has no
stable-alias convention the way Mistral's "-latest" does). A version bump with
no exact entry is priced at the Jev family rate (JEV_FAMILY_PRICING) rather than
falling through to $0: TypeSafe silently moved to jev-1.14.0 on 2026-10-22 and
every Jev call was logged at $0 for three days. Add an exact entry if TypeSafe
ever announces a different rate for a version.
"""

# USD per 1,000,000 tokens.
MODEL_PRICING_PER_1M_TOKENS = {
    "mistral-large-latest":  {"input": 0.50, "output": 1.50},
    # Mistral Large 4, official pricing page checked 2026-11-12: $0.70/M input, $2.10/M output.
    "mistral-large-4":       {"input": 0.70, "output": 2.10},
    "mistral-medium-latest": {"input": 1.50, "output": 7.50},
    # Mistral Small 4, official pricing page checked 2026-10-20: $0.15/M input, $0.60/M output.
    "mistral-small-latest":  {"input": 0.15, "output": 0.60},
    "mistral-embed":         {"input": 0.10, "output": 0.00},
    "jev-1.13.0":            {"input": 0.042, "output": 0.00},
    "jev-1.14.0":            {"input": 0.042, "output": 0.00},
}

# Any other "jev-<version>" string: same account rate, see module docstring.
JEV_FAMILY_PRICING = {"input": 0.042, "output": 0.00}


# USD per request, for models billed per call rather than per token (logged with 0 tokens).
PER_REQUEST_PRICING_USD = {
    # Linkup /v1/fetch, standard mode: upper bound of the published $0.001-0.006 range (exact price unknown).
    "linkup-fetch-standard": 0.006,
    # Linkup /v1/search, fast searchResults: reference price is $0.005 per successful call.
    "linkup-search-fast": 0.005,
    # Linkup /v1/search, standard sourcedAnswer: ESTIMATE pending dashboard confirmation. Used only by the
    # P3 shadow run; n_answer_calls is stored separately so the report can recompute on the confirmed price.
    "linkup-search-standard": 0.010,
    # Linkup /v1/search, standard depth + outputType=structured: $0.006 per docs.linkup.so pricing page (2026-12-19).
    "linkup-search-structured": 0.006,
}


def pricing_for(model: str) -> dict | None:
    """Per-1M-token rates for a model, or None if it isn't priced."""
    if model in MODEL_PRICING_PER_1M_TOKENS:
        return MODEL_PRICING_PER_1M_TOKENS[model]
    if isinstance(model, str) and model.startswith("jev-"):
        return JEV_FAMILY_PRICING
    return None


def compute_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Estimated USD cost of one call. Returns 0.0 for a model not in the
    pricing table above (fails open -- an unpriced call is logged with a
    visible $0 rather than raising and losing the token counts entirely).
    """
    if model in PER_REQUEST_PRICING_USD:
        return PER_REQUEST_PRICING_USD[model]
    pricing = pricing_for(model)
    if pricing is None:
        return 0.0
    return (prompt_tokens * pricing["input"] + completion_tokens * pricing["output"]) / 1_000_000
