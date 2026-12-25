import json
import sys

import httpx
from mistralai.client.errors.sdkerror import SDKError
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential


def _mistral_status_code(exc: SDKError) -> int | None:
    """Read the HTTP status without depending on SDKError's message text."""
    status_code = getattr(exc, "status_code", None)
    if status_code is None:
        for response_attr in ("response", "raw_response"):
            response = getattr(exc, response_attr, None)
            status_code = getattr(response, "status_code", None)
            if status_code is not None:
                break
    try:
        return int(status_code) if status_code is not None else None
    except (TypeError, ValueError):
        return None


def is_mistral_retryable(exc: BaseException) -> bool:
    """Shared retryable-error predicate for every Mistral-backed retry
    (competitor.py, extractor.py). Story 5.3, AD-8 -- one canonical definition
    instead of independently-drifting copies.
    """
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, json.JSONDecodeError):
        return True
    if not isinstance(exc, SDKError):
        return False
    status_code = _mistral_status_code(exc)
    return status_code == 429 or (status_code is not None and 500 <= status_code <= 599)


def mistral_json(content):
    """json.loads a chat completion's content. Some Mistral models (aliases like
    mistral-large-latest can be re-pointed) return a list of chunks (thinking +
    text) instead of a str -- keep only the text chunks."""
    if isinstance(content, list):
        content = "".join(getattr(c, "text", "") for c in content if getattr(c, "type", None) == "text")
    return json.loads(content)


def build_retry(
    predicate,
    *,
    wait_multiplier: float,
    wait_min: float,
    wait_max: float,
    stop_attempts: int | None,
    reraise: bool = True,
    before_sleep=None,
):
    """Construct a tenacity retry decorator from its wait/stop numbers. Story 5.3,
    AD-8 -- factors the *construction pattern* shared by storage.py's postgrest
    retry and the three Mistral-backed retries, not a single shared policy value:
    each call site still supplies its own predicate and numbers, since the
    failure classes and backoff budgets genuinely differ per site.

    stop_attempts=None means unbounded -- tenacity's own behavior when no stop=
    is passed -- making an unbounded retry an explicit, visible parameter at the
    call site instead of a silent omission.
    """
    kwargs = dict(
        retry=retry_if_exception(predicate),
        wait=wait_exponential(multiplier=wait_multiplier, min=wait_min, max=wait_max),
        reraise=reraise,
    )
    if stop_attempts is not None:
        kwargs["stop"] = stop_after_attempt(stop_attempts)
    if before_sleep is not None:
        kwargs["before_sleep"] = before_sleep
    return retry(**kwargs)


def log_retry_attempt(retry_state) -> None:
    """tenacity before_sleep hook for competitor.py's and extractor.py's
    Mistral retry decorators (passed as build_retry(..., before_sleep=...)).
    Without this, a run stuck retrying a slow/503 Mistral looks identical to a
    hung process for minutes at a time -- print each failed attempt so it's
    visible instead of silent. Lives here, not storage.py, since it's a
    Mistral-retry concern like the rest of this module (Story 5.3 review).
    """
    exc = retry_state.outcome.exception()
    print(
        f"  [Mistral] attempt {retry_state.attempt_number} failed "
        f"({type(exc).__name__}: {exc}) -- retrying...",
        file=sys.stderr,
    )
