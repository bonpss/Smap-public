"""Admission gate (2026-09-25): one Jev question, right after Step 1, deciding
whether a company belongs in the base. Owner's rules:

  admitted  startups and scale-ups whose product is technology, and companies
            that rely on their own technology to operate or deliver a service
            (tech-enabled manufacturers, mines, clinics, banks, law or
            accounting firms, managed services, AI implementation firms);
            consumer brands (food, supplements, cosmetics) -- FoodTech and
            Consumer Tech exist for them; gambling and prediction markets;
            early or stealth companies whose website says little.
  established  large long-established companies: admitted, visible and given
            competitors like any other ("a big tech group must not be
            hidden"), just labelled for the later funding/acquisition work.
  refused   agencies and consultancies selling people's time with no product
            of their own, businesses with no technology (restaurants, shops,
            craftsmen, installers, classic real estate), adult content,
            consumer weapons, speculative or pyramid-scheme crypto, scams and
            parked domains.

A company is refused only when Jev is confident (>= REFUSE_MIN): on the
2,769 startups of the base, lower-confidence "agency" calls included AI
consulting firms the owner wants to keep.
"""
from typesafe_sdk import Choice

from competitor import _jev_client
from pipeline_v3 import _jev_retry
from storage import REFUSED_ADMISSIONS, log_api_call

REFUSE_MIN = 0.8
ESTABLISHED_MIN = 0.6
REFUSED = REFUSED_ADMISSIONS
REFUSAL_REASONS = {
    "agency": "agence ou cabinet qui vend du temps, sans produit propre",
    "non_tech": "entreprise sans technologie propre",
    "forbidden": "contenu interdit",
    "fraudulent": "site frauduleux ou nom de domaine à vendre",
}

ADMISSION_QUESTION = Choice(
    instructions="Which of these best describes this company, based on its name, website and description?",
    criteria={
        "startup": ("A startup or scale-up whose product is technology, or a company that relies on its own technology "
                    "to operate or deliver its service -- tech-enabled manufacturers, mines, clinics, banks, law or "
                    "accounting firms, managed services, AI implementation firms. Also consumer brands of food, "
                    "supplements or cosmetics and their online shops, gambling or prediction-market companies, and "
                    "early or stealth companies whose website says little yet."),
        "established": "A large, long-established company (public or major private), e.g. Google, SAP, Salesforce, Siemens, SpaceX.",
        "non_tech": ("A business with no technology of its own in its product or operations: restaurant, physical shop, "
                     "craftsman or installer, classic real estate."),
        "agency": ("An agency or consultancy that sells people's time without a product of its own: marketing, web or "
                   "design agency, software development shop, IT services, general consultancy."),
        "forbidden": "Adult content, consumer weapons, speculative or pyramid-scheme crypto.",
        "fraudulent": "A scam, fake or impersonating website, or a parked domain for sale -- not a real company.",
    })


class AdmissionRefused(ValueError):
    """Raised by extractor.extract() for a refused company. A ValueError, so the
    ingestion worker marks the queue row as failed with this message."""


def decide_admission(probabilities: dict[str, float]) -> str:
    """'startup' / 'established' / one of REFUSED."""
    top = max(probabilities, key=probabilities.get)
    if top in REFUSED and probabilities[top] >= REFUSE_MIN:
        return top
    if probabilities.get("established", 0.0) >= ESTABLISHED_MIN:
        return "established"
    return "startup"


@_jev_retry
def _ask(state: str) -> dict[str, float]:
    response = _jev_client().system_one(state=state, questions={"q": ADMISSION_QUESTION})
    log_api_call("admission_gate", response.model, response.usage.input_tokens or 0, response.usage.output_tokens or 0)
    return dict(response.answers["q"].probabilities)


def check_admission(step1: dict, website: str | None) -> str:
    """Admission of a company from its Step 1 output."""
    state = (f"Company: {step1.get('name') or 'Unknown'}\nWebsite: {website or ''}\n"
             f"Description: {step1.get('description') or '(no description available)'}")
    return decide_admission(_ask(state))
