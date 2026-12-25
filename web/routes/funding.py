"""The funding panel's data endpoints (SQLite store or Supabase projection per FUNDING_READ, 404 unless FUNDING_PROTO=1)."""
import traceback
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from funding import panel as funding_panel
import review as manual_review
from web import edit_mode

router = APIRouter()
OWNER_ONLY_FLAGS = {"doublon possible", "libellé incohérent"}


@router.get("/api/funding/acquired")
def api_funding_acquired():
    """Every company the funding store knows to have been bought, for the graph's marker. Declared BEFORE
    /api/funding/{domain} on purpose: FastAPI matches in declaration order, so the other way round this path
    would arrive as a domain named "acquired". 404 unless FUNDING_PROTO=1."""
    if not funding_panel.ENABLED:
        raise HTTPException(status_code=404, detail="Not found")
    try:
        return {"acquired": funding_panel.acquired_targets(), "shutdown": funding_panel.shutdown_targets()}
    except Exception as e:
        print(f"[funding] acquired: {type(e).__name__}: {e}\n{traceback.format_exc()}", flush=True)
        raise HTTPException(status_code=503, detail=f"Funding store unavailable: {type(e).__name__}: {e}")


class AcquisitionRejection(BaseModel):
    """The deal the owner marks false, by its natural key (migration 035). The names travel only to be stored
    readable."""
    acquirer_key: str = Field(min_length=1, max_length=200)
    target_key: str = Field(min_length=1, max_length=200)
    acquirer_name: str | None = Field(default=None, max_length=300)
    target_name: str | None = Field(default=None, max_length=300)


@router.post("/api/funding/acquisition/reject", status_code=204,
             dependencies=[Depends(manual_review.invalidates_pending_count)])
def api_reject_acquisition(request: Request, rejection: AcquisitionRejection):
    """Owner-only: the "✕ faux" on a deal of the funding panel. Stored in rejected_acquisitions (migration 035) and
    subtracted by every reader, because `acquisitions` itself is rewritten by the next publish. auth_gate already
    keeps /api/funding/ to the owner; checked again here because this one WRITES -- and since 2026-10-09 only in edit
    mode (web/edit_mode.py), the only state in which the page draws the button: a tab left open from before edit
    mode was switched off elsewhere gets a 403 instead of writing.

    502 when it cannot be written: a deal that comes back on the next load must not look like one removed."""
    edit_mode.require_edit(request)
    try:
        from storage import _client
        from funding import rejections
        rejections.reject(_client(), rejection.acquirer_key.strip(), rejection.target_key.strip(),
                          (rejection.acquirer_name or "").strip() or None, (rejection.target_name or "").strip() or None)
    except Exception as e:
        print(f"[funding] reject {rejection.acquirer_key}/{rejection.target_key}: {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=502, detail=f"Rachat non retiré ({type(e).__name__}).")


class NewsRejection(BaseModel):
    """An article the owner says is not about the startup of this page (migration 037). The startup is named by
    the page's domain and resolved here, not taken from the client; the title travels as the fallback key and to
    be stored readable."""
    domain: str = Field(min_length=1, max_length=300)
    url: str = Field(min_length=1, max_length=2000)
    title: str | None = Field(default=None, max_length=500)


class FundingRoundRetraction(BaseModel):
    domain: str = Field(min_length=1, max_length=300)
    round_id: int = Field(gt=0)


class FundingRoundRestore(BaseModel):
    domain: str = Field(min_length=1, max_length=300)
    round_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/api/funding/round/retract", status_code=204)
def api_retract_round(request: Request, retraction: FundingRoundRetraction):
    """Owner-only soft retraction, scoped to the startup on the current fiche."""
    edit_mode.require_edit(request)
    if funding_panel.read_source() != "supabase":
        raise HTTPException(status_code=409, detail="La rétraction exige le panneau de projection Supabase.")
    try:
        from storage import _client, _execute
        from funding import supa_queries
        client = _client()
        domain = retraction.domain.lower().replace("www.", "").strip("/")
        startup = supa_queries.startup_for_domain(client, domain)
        if startup is None:
            raise HTTPException(status_code=404, detail="Startup inconnue.")
        round_rows = _execute(client.table("funding_rounds").select("*")
                              .eq("id", retraction.round_id).eq("startup_id", startup["id"])
                              .is_("retracted_at", "null").limit(1)).data or []
        if not round_rows:
            raise HTTPException(status_code=404, detail="Levée inconnue.")
        round_ = round_rows[0]
        sources = _execute(client.table("funding_fact_sources").select("evidence_quote,funding_sources(url)")
                           .eq("fact_type", "round").eq("fact_id", retraction.round_id)).data or []
        source_refs = [{"url": row["funding_sources"]["url"], "evidence_quote": row.get("evidence_quote")}
                       for row in sources if row.get("funding_sources")]
        from funding.round_rejections import round_fingerprint
        fingerprint = round_fingerprint(round_, source_refs)
        owner_id = getattr(request.state, "user", {}).get("id")
        if owner_id is None:
            raise RuntimeError("owner identity unavailable")
        saved = _execute(client.table("rejected_funding_rounds").upsert({
            "startup_id": startup["id"], "round_fingerprint": fingerprint,
            "owner_user_id": owner_id, "round_snapshot": {**round_, "source_refs": source_refs}, "revoked_at": None,
        }, on_conflict="startup_id,round_fingerprint").select("startup_id,round_fingerprint")).data or []
        if not saved:
            raise RuntimeError("round verdict write returned no row")
        updated = _execute(client.table("funding_rounds")
                           .update({"retracted_at": datetime.now(timezone.utc).isoformat()})
                           .eq("id", retraction.round_id).eq("startup_id", startup["id"])
                           .is_("retracted_at", "null").select("id")).data or []
        if not updated:
            raise RuntimeError("round projection update returned no row")
    except HTTPException:
        raise
    except Exception as e:
        print(f"[funding] retract round {retraction.round_id}: {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=502, detail="Levée non retirée.")


@router.post("/api/funding/round/restore", status_code=204)
def api_restore_round(request: Request, restore: FundingRoundRestore):
    """Revoke the durable owner verdict and reactivate any matching current projection row."""
    edit_mode.require_edit(request)
    if funding_panel.read_source() != "supabase":
        raise HTTPException(status_code=409, detail="La restauration exige le panneau de projection Supabase.")
    try:
        from storage import _client, _execute
        from funding import round_rejections, supa_queries
        client = _client()
        startup = supa_queries.startup_for_domain(client, restore.domain)
        if startup is None:
            raise HTTPException(status_code=404, detail="Startup inconnue.")
        sid = startup["id"]
        rows = _execute(client.table("rejected_funding_rounds")
                        .select("startup_id,round_fingerprint,round_snapshot,revoked_at")
                        .eq("startup_id", sid).eq("round_fingerprint", restore.round_fingerprint).limit(1)).data or []
        if not rows:
            raise HTTPException(status_code=404, detail="Rétraction inconnue.")
        verdict = rows[0]
        current = _execute(client.table("funding_rounds").select("*").eq("startup_id", sid)).data or []
        hidden = [r for r in current if r.get("retracted_at") is not None]
        source_refs = {}
        if hidden:
            citations = _execute(client.table("funding_fact_sources").select(
                "fact_id,evidence_quote,funding_sources(url)"
            ).eq("fact_type", "round").in_("fact_id", [r["id"] for r in hidden])).data or []
            for citation in citations:
                source = citation.get("funding_sources") or {}
                if source.get("url"):
                    source_refs.setdefault(citation["fact_id"], []).append(
                        {"url": source["url"], "evidence_quote": citation.get("evidence_quote")})
        for round_ in hidden:
            if not round_rejections.round_matches_verdict(round_, source_refs.get(round_["id"], []), verdict):
                continue
            updated = _execute(client.table("funding_rounds").update({"retracted_at": None})
                               .eq("id", round_["id"]).eq("startup_id", sid)
                               .eq("retracted_at", round_["retracted_at"]).select("id")).data or []
            if not updated:
                raise RuntimeError("round projection restore returned no row")
        if verdict.get("revoked_at") is None:
            restored = _execute(client.table("rejected_funding_rounds")
                                .update({"revoked_at": datetime.now(timezone.utc).isoformat()})
                                .eq("startup_id", sid).eq("round_fingerprint", restore.round_fingerprint)
                                .is_("revoked_at", "null").select("round_fingerprint")).data or []
            if not restored:
                raise RuntimeError("round verdict revoke returned no row")
    except HTTPException:
        raise
    except Exception as e:
        print(f"[funding] restore round {restore.round_fingerprint}: {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=502, detail="Levée non restaurée.")


@router.post("/api/funding/news/reject", status_code=204,
             dependencies=[Depends(manual_review.invalidates_pending_count)])
def api_reject_news(request: Request, rejection: NewsRejection):
    """Owner-only: the "✕ pas lui" on an item of the panel's "Dernières news". Stored in rejected_news (migration
    037) on (startup, normalised URL) plus the headline, and subtracted by the readers -- funding_news itself is
    rewritten by the next publish. Re-checked here although auth_gate keeps /api/funding/ to the owner: it WRITES.

    404 for a domain the map does not know, 502 when it cannot be written: an item that comes back on the next
    load must not look like one removed. Owner in edit mode only, as for the deal above."""
    edit_mode.require_edit(request)
    try:
        from storage import _client
        from funding import news_rejections, supa_queries
        client = _client()
        sid = supa_queries.id_for_domain(client, rejection.domain)
        if sid is not None:
            news_rejections.reject(client, sid, rejection.url.strip(), (rejection.title or "").strip() or None)
    except Exception as e:
        print(f"[funding] reject news {rejection.domain} {rejection.url}: {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=502, detail=f"Article non retiré ({type(e).__name__}).")
    if sid is None:
        raise HTTPException(status_code=404, detail="Startup inconnue.")


@router.get("/api/funding/{domain}")
def api_funding(domain: str, request: Request):
    """Funding panel data: reads funding_panel.read_source() (SQLite or Supabase). 404 unless FUNDING_PROTO=1,
    and the panel only calls it when that flag is on, so prod pages are byte-for-byte unchanged."""
    if not funding_panel.ENABLED:
        raise HTTPException(status_code=404, detail="Not found")
    can_reject = edit_mode.is_on(request)
    can_retract_rounds = can_reject and funding_panel.read_source() == "supabase"
    try:
        data = funding_panel.funding_for_domain(domain)
        if data is not None:
            data = data.copy()
            startup_id = data.pop("_startup_id", None)
            if not edit_mode.is_owner(request):
                def without_quotes(fact):
                    fact = {**fact, "sources": [
                        {key: value for key, value in source.items() if key != "quote"}
                        for source in fact["sources"]
                    ]}
                    if "flags" in fact:  # data-quality review cues are the owner's to-do, not member content
                        fact["flags"] = [x for x in fact["flags"] if x not in OWNER_ONLY_FLAGS]
                    return fact

                for section in ("rounds", "rounds_other", "acquisitions", "acquired_by"):
                    data[section] = [without_quotes(fact) for fact in data[section]]
                if data.get("valuation") is not None:
                    data["valuation"] = without_quotes(data["valuation"])
            if can_retract_rounds and startup_id:
                from storage import _client
                from funding.round_rejections import active_verdicts
                from funding.report import fmt_amount, fmt_date, fmt_type
                verdicts = active_verdicts(_client(), startup_id)
                data["retracted_rounds"] = []
                for verdict in verdicts:
                    snapshot = verdict.get("round_snapshot") or {}
                    amount = snapshot.get("amount")
                    data["retracted_rounds"].append({
                        "round_fingerprint": verdict["round_fingerprint"],
                        "round_type": fmt_type(snapshot.get("round_type") or "undisclosed"),
                        "amount_raw": snapshot.get("amount_raw") or
                                      (fmt_amount(amount, snapshot.get("currency")) if amount is not None else None),
                        "announced_date": fmt_date(snapshot.get("announced_date")),
                    })
    except Exception as e:
        # The traceback goes to the journal and the message into the response. A 503 carrying only the exception
        # CLASS cost an evening of guessing once: "ModuleNotFoundError" says nothing about which module, and the
        # route is owner-only, so there is nobody to leak it to.
        print(f"[funding] {domain}: {type(e).__name__}: {e}\n{traceback.format_exc()}", flush=True)
        raise HTTPException(status_code=503, detail=f"Funding store unavailable: {type(e).__name__}: {e}")
    if data is None:
        raise HTTPException(status_code=404, detail="Pas de données de levée pour cette startup.")
    # the panel draws the owner's "✕ faux" on each deal only when this says the account can use it: the owner, in
    # edit mode (2026-10-09) -- outside it he sees the panel exactly as a member would
    data["can_reject"] = can_reject
    data["can_retract_rounds"] = can_retract_rounds
    # and the "✕ pas lui" on each news item (migration 037); each item already carries its url and title
    data["can_reject_news"] = data["can_reject"]
    return data
