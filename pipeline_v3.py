"""Classification v3: Jev for every step after Step 1. In production since
2026-09-24 (extractor.extract(); the v1 Mistral classifier was retired on
2026-10-25); Mistral only does Step 1
(free-text extraction -- name, country, description -- which Jev can't do:
it answers closed questions, it doesn't write). Runs on taxonomy_v3.

  guardrails, asked FIRST (each removes a sector from the options):
      - AI: does the company build AI, only use it, or neither? Only
        "builds" keeps AI & ML open; "uses" gives the "AI" tag instead.
        Asking it after the sector choice and falling back to Jev's second
        choice picked near-random sectors (EliseAI -> GovTech): 69/500.
      - Hardware (H1): does the company sell hardware as such, or a
        machine/system from another domain that contains hardware (robot,
        aircraft, medical device, heat pump...)? "domain_system" removes
        Hardware -- it was added as a secondary to 24/63 hardware-related
        startups. "none" (software) keeps it open for Hardware's software
        subsector (AI-Driven Chip Design & Verification).
  2a  primary sector: Choice over the sectors, each described by its
      definition and the subsectors it covers; secondaries: one Score per
      sector (0 unrelated / 1 market only / 2 secondary domain / 3 primary
      domain), kept when P(level >= 2) > JEV_SECONDARY_THRESHOLD, max 2,
      Enterprise Software never a secondary.
  2b  Jev Choice among each sector's subsector definitions; a sector with no
      fitting subsector ("Uncategorized") is dropped unless it's the only one
      -- the one structural replacement for v1's post-hoc rules.
  2c  Jev Choice among the subsector's sub-subsectors plus a "none" option
      (a per-label yes/no Noul almost never said yes: 1/30 vs 5/30).

History: v3 was chosen over v1 and v2 (Mistral 2a + Jev) on the owner's
reviews -- 43 of 50 startups judged. v2 was removed on 2026-09-24 (B6); its
guardrail and 2b blocks now live here.
"""
from collections.abc import Callable

from typesafe_sdk import Choice, Score

from competitor import _is_typesafe_retryable, _jev_client
from retry import build_retry
from storage import log_api_call
from taxonomy_v3 import SECTOR_DEFINITIONS, SUBSECTOR_DEFINITIONS, TAXONOMY

AI = "AI & Machine Learning"
HARDWARE = "Hardware"
AI_TAG = "AI"  # T1/T5: tag for companies whose product uses or is built for AI without being an AI & ML company
NONE = "None of these"
MAX_SUBSECTORS_TOTAL = 3
MAX_SUB_SUBSECTORS = 4
SECOND_SUBSECTOR_MIN_PROB = 0.3  # a 2nd subsector is kept only when Jev genuinely hesitates
JEV_SECONDARY_THRESHOLD = 0.9  # picked in all 77 LOOCV folds of the 2026-09-23 bake-off

AI_GATE_INSTRUCTIONS = "Does this company BUILD artificial intelligence, or does it only USE AI inside a product for some other purpose?"
# T2: "builds" used to catch enterprise agent platforms sold to business teams
# (Altilia) -- the customer must be building its OWN AI. G1: models sold as
# APIs and tooling to evaluate or supervise AI count as building it;
# governing AI usage doesn't. H3: an AI chip is a hardware product.
AI_GATE_CRITERIA = {
    "builds": ("The company builds AI itself: the product IS an AI model (including models sold as an API -- "
               "speech, vision, language), or infrastructure/tools that developers and ML teams use to build, "
               "train, run, evaluate or supervise their OWN AI models and agents (agent frameworks and runtimes, "
               "agent memory, evaluation and benchmarking, human-in-the-loop for agents), or a firm that builds and "
               "implements AI for its clients. Governing AI usage and risk is NOT building AI "
               "(Cybersecurity > AI Risk Management)."),
    "uses": ("The company sells a product for a job, industry or function that is powered by AI. The customer buys "
             "the outcome, not the AI -- including platforms where business teams deploy ready-made or custom AI "
             "agents to automate their own work, and chips or hardware built for AI workloads (an AI chip is a "
             "hardware product)."),
    "none": "The product does not meaningfully involve AI.",
}

HW_GATE_INSTRUCTIONS = (
    "Does this company sell hardware as such, or a machine or system from another domain that contains hardware?"
)
HW_GATE_CRITERIA = {
    "sells_hardware": (
        "The company's business is hardware itself: chips and semiconductors (including AI chips), sensors, "
        "electronic components, photonics, advanced materials, consumer electronics devices sold as products "
        "(wearables, smart glasses, consoles, smart home devices) -- or making hardware for others: contract and "
        "precision manufacturing services, chip design and verification software."
    ),
    "domain_system": (
        "The company sells a machine or system that belongs to another domain and happens to contain hardware: a "
        "robot, an aircraft or drone, a vehicle, a medical device, an energy or heating system, a satellite, a "
        "defense system, a quantum computer, a space observation system."
    ),
    "none": "The product is not a physical product (software, services, platforms).",
}

_JEV_PRIMARY_INSTRUCTIONS = (
    "Which sector describes WHAT this company's product IS (its core technology or "
    "primary domain), not the industries it sells into?"
)
_JEV_SECONDARY_RUBRIC = [
    "Unrelated: this sector has nothing to do with the company.",
    "Market only: the company sells into or serves customers in this sector, but its product is not itself a product of this sector.",
    "Secondary domain: the product is partly a product of this sector -- a real, significant secondary part of what it is.",
    "Primary domain: this sector is the core of what the product is.",
]
_SCORE_SECTORS = [s for s in TAXONOMY if s != "Uncategorized"]
_AI_RULE = (" Only count it when the product IS an AI model or AI infrastructure itself -- "
            "NOT an application that merely uses AI or AI agents.")

# Transient TypeSafe failures only (same predicate as competitor.py's Jev
# path). A single ingestion chains ~5-8 of these calls, so the budget stays
# short: a TypeSafe outage fails the ingestion (retryable from the queue)
# instead of stalling it for minutes.
_jev_retry = build_retry(_is_typesafe_retryable, wait_multiplier=2, wait_min=2, wait_max=30, stop_attempts=4)


def _state(step1: dict) -> str:
    return f"Company: {step1.get('name') or 'Unknown'}\nDescription: {step1.get('description') or '(no description available)'}"


@_jev_retry
def _jev_ask(state: str, questions: dict, call_type: str) -> dict:
    response = _jev_client().system_one(state=state, questions=questions)
    log_api_call(call_type, response.model, response.usage.input_tokens or 0, response.usage.output_tokens or 0)
    return response.answers


def _jev_choice(state: str, instructions: str, criteria: dict, call_type: str):
    return _jev_ask(state, {"q": Choice(instructions=instructions, criteria=criteria)}, call_type)["q"]


# ── guardrails ────────────────────────────────────────────────────────────────

def ai_gate(step1: dict) -> str:
    """'builds' / 'uses' / 'none'."""
    return _jev_choice(_state(step1), AI_GATE_INSTRUCTIONS, AI_GATE_CRITERIA, "v3_ai_gate").choice


def hardware_gate(step1: dict) -> str:
    """'sells_hardware' / 'domain_system' / 'none'."""
    return _jev_choice(_state(step1), HW_GATE_INSTRUCTIONS, HW_GATE_CRITERIA, "v3_hardware_gate").choice


# ── 2a: sectors ───────────────────────────────────────────────────────────────

def _pick_sectors_jev(primary: str, secondary_scores: dict[str, float]) -> list[str]:
    """Primary first, then up to 2 secondaries above JEV_SECONDARY_THRESHOLD,
    strongest first. Enterprise Software is never a secondary (Jev
    over-triggers it; without this every Jev variant fell below Mistral).
    """
    secondaries = sorted(
        (s for s, p in secondary_scores.items()
         if p > JEV_SECONDARY_THRESHOLD and s != primary and s != "Enterprise Software"),
        key=lambda s: -secondary_scores[s],
    )
    return [primary, *secondaries[:2]]


def _covers(sector: str) -> str | None:
    """The sector's definition followed by the subsectors it covers."""
    subs = [s for s in TAXONOMY[sector] if s != "Uncategorized"]
    parts = [SECTOR_DEFINITIONS.get(sector), f"Covers: {', '.join(subs)}." if subs else None]
    return " ".join(p for p in parts if p) or None


def sectors_jev(step1: dict, allow_ai: bool = True,
                allow_hardware: bool = True) -> tuple[list[str], dict[str, float], dict[str, float]]:
    """-> (sectors, primary Choice probabilities, secondary Score P(level >= 2)).
    allow_ai / allow_hardware = False remove AI & ML / Hardware from both the
    primary and secondary options (per the two guardrails)."""
    state = _state(step1)
    excluded = ({AI} if not allow_ai else set()) | ({HARDWARE} if not allow_hardware else set())
    options = [s for s in TAXONOMY if s not in excluded]
    criteria = {s: _covers(s) for s in options}
    criteria["Uncategorized"] = "None of the other sectors fits."
    primary = _jev_ask(state, {"q": Choice(
        instructions=_JEV_PRIMARY_INSTRUCTIONS + " Pick the sector whose subsectors contain what this product is.",
        criteria=criteria,
    )}, "v3_step2a_primary")["q"]

    questions = {}
    for s in (s for s in _SCORE_SECTORS if s not in excluded):
        instructions = f'How does the "{s}" sector relate to what this company\'s product is? {_covers(s) or ""}'
        if s == AI:
            instructions += _AI_RULE
        questions[s] = Score(instructions=instructions, criteria=_JEV_SECONDARY_RUBRIC)
    answers = _jev_ask(state, questions, "v3_step2a_secondary")
    secondary = {s: answers[s].probabilities.get(2, 0.0) + answers[s].probabilities.get(3, 0.0) for s in questions}

    return _pick_sectors_jev(primary.choice, secondary), dict(primary.probabilities), secondary


# ── 2b: subsectors ────────────────────────────────────────────────────────────

def subsector_probabilities(step1: dict, sector: str) -> dict[str, float]:
    """Jev's raw 2b answer for one sector: {subsector: probability} (also read
    by taxonomy_diagnostic.py for hesitations between subsectors)."""
    available = list(TAXONOMY.get(sector, {}))
    if not available:
        return {"Uncategorized": 1.0}
    if len(available) == 1:
        return {available[0]: 1.0}
    criteria = {s: SUBSECTOR_DEFINITIONS.get(s) for s in available}
    if "Uncategorized" in criteria:
        criteria["Uncategorized"] = "None of the other subsectors fits this company."
    answer = _jev_choice(
        _state(step1),
        f'Within the "{sector}" sector, which subsector best describes WHAT this company\'s product is?',
        criteria,
        "v3_step2b",
    )
    return dict(answer.probabilities)


def pick_subsectors(probabilities: dict[str, float]) -> dict[str, float]:
    """Jev's top pick, plus a second one when it genuinely hesitates."""
    ranked = sorted(probabilities.items(), key=lambda x: -x[1])
    top, top_p = ranked[0]
    picked = {top: top_p}
    for sub, p in ranked[1:]:
        if sub != "Uncategorized" and p >= SECOND_SUBSECTOR_MIN_PROB:
            picked[sub] = p
            break
    return picked


def _subsectors_for(step1: dict, sector: str) -> dict[str, float]:
    return pick_subsectors(subsector_probabilities(step1, sector))


def subsectors_step(step1: dict, sectors: list[str]) -> tuple[list[str], list[tuple[str, str, float]]]:
    """2b for every sector, then drop sectors with no fitting subsector, then
    cap at MAX_SUBSECTORS_TOTAL. Returns (surviving sectors, (sector, subsector, prob) pairs).
    """
    sectors = list(sectors)
    by_sector = {sector: _subsectors_for(step1, sector) for sector in sectors}

    # A sector none of whose subsectors fits (Jev picks "Uncategorized") isn't
    # one of the company's sectors -- drop it, unless it's the only one. This
    # replaces v1's Step 5 confidence pruning.
    for sector in list(sectors):
        by_sector[sector].pop("Uncategorized", None)
        if not by_sector[sector]:
            if len(sectors) > 1:
                sectors.remove(sector)
                del by_sector[sector]
            else:
                by_sector[sector] = {"Uncategorized": 1.0}

    # Every sector keeps its best subsector first, then the remaining slots go
    # to the most confident second choices.
    firsts = [(sec, max(subs, key=subs.get), max(subs.values())) for sec, subs in by_sector.items()]
    first_keys = {(sec, sub) for sec, sub, _ in firsts}
    seconds = sorted(
        ((sec, sub, p) for sec, subs in by_sector.items() for sub, p in subs.items() if (sec, sub) not in first_keys),
        key=lambda x: -x[2],
    )
    return sectors, (firsts + seconds)[:MAX_SUBSECTORS_TOTAL]


# ── 2c: sub-subsectors ────────────────────────────────────────────────────────

def _sub_subsectors_jev(step1: dict, sector: str, subsector: str) -> dict[str, float]:
    labels = TAXONOMY[sector][subsector]
    answer = _jev_ask(_state(step1), {"q": Choice(
        instructions=f'This company is in "{subsector}". Which of these more specific categories describes what its product is?',
        criteria={**{label: None for label in labels}, NONE: "None of these categories fits this company's product."},
    )}, "v3_step2c")["q"]
    picked = {}
    for label, p in sorted(answer.probabilities.items(), key=lambda x: -x[1]):
        if label == NONE:
            break
        if not picked or p >= SECOND_SUBSECTOR_MIN_PROB:
            picked[label] = p
        if len(picked) == 2:
            break
    return picked


def sub_subsectors_step(pairs: list[tuple[str, str, float]],
                        pick: Callable[[str, str], dict[str, float]]) -> list[str]:
    """`pick(sector, subsector)` -> {label: confidence}, only called for
    subsectors that define sub-subsectors. Keeps the MAX_SUB_SUBSECTORS best.
    """
    best: dict[str, float] = {}
    for sector, subsector, _ in pairs:
        if not TAXONOMY.get(sector, {}).get(subsector):
            continue
        for label, conf in pick(sector, subsector).items():
            if conf > best.get(label, -1):
                best[label] = conf
    return [l for l, _ in sorted(best.items(), key=lambda x: -x[1])][:MAX_SUB_SUBSECTORS]


# ── entry point ───────────────────────────────────────────────────────────────

def assemble(sectors: list[str], pairs: list[tuple[str, str, float]], sub_subsectors: list[str],
             sector_confidences: dict[str, float], debug: dict) -> dict:
    """sectors/subsectors/sub_subsectors and their confidences, plus:
    - ai_usage: the AI guardrail's answer ('builds' / 'uses' / 'none')
    - tags: ["AI"] when the company uses AI, or builds hardware for AI,
      without being an AI & ML company -- keeps that visible without putting
      AI apps in AI & ML, and so in every AI company's competitor pool
    - debug (never stored: extractor.extract() keeps only its _V3_KEYS)
    """
    return {
        "ai_usage": debug.get("ai_gate"),
        "tags": [AI_TAG] if debug.get("ai_gate") == "uses" else [],
        "sectors": sectors,
        "subsectors": list(dict.fromkeys(sub for _, sub, _ in pairs)) or ["Uncategorized"],
        "sub_subsectors": sub_subsectors,
        "sector_confidences": {s: sector_confidences.get(s, 0.0) for s in sectors},
        "subsector_confidences": {sec: {sub: p for s2, sub, p in pairs if s2 == sec} for sec in sectors},
        "debug": debug,
    }


def classify_v3(step1: dict) -> dict:
    gate = ai_gate(step1)
    hw_gate = hardware_gate(step1)
    sectors, primary_probs, secondary = sectors_jev(
        step1, allow_ai=gate == "builds", allow_hardware=hw_gate != "domain_system")

    sectors, pairs = subsectors_step(step1, sectors)
    sub_subsectors = sub_subsectors_step(pairs, lambda sector, subsector: _sub_subsectors_jev(step1, sector, subsector))
    return assemble(sectors, pairs, sub_subsectors, {s: primary_probs.get(s, secondary.get(s, 0.0)) for s in sectors},
                    {"ai_gate": gate, "hardware_gate": hw_gate})
