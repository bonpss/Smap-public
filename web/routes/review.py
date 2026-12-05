"""The owner's manual review (/review) and its actions."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from storage import dismiss_news_review
import review as manual_review
from web import edit_mode

router = APIRouter()
_INVALIDATES_BADGE = [Depends(manual_review.invalidates_pending_count)]


@router.get("/review", response_class=HTMLResponse)
def review_page(request: Request):
    """Owner-only manual review (review.py): the news whose company is not in compspro -- the backfill's
    leftovers and, later, the tracking's daily output -- plus the funding prototype's own queues when that flag
    is on. Each section degrades to a note of its own when its store is unreachable, so one broken backend never
    takes the page down (which is how this page came to answer 500: a FUNDING_DB under a deleted worktree)."""
    return HTMLResponse(content=edit_mode.render(manual_review.render(), request))


@router.get("/api/review/count")
def api_review_count():
    """Owner-only (auth_gate's /api/review/ prefix): the three queues' sizes for the badge on the home page's
    /review icon. Always 200 -- review.pending_count() counts an unreachable queue as 0, because a badge that
    cannot be computed is simply not shown."""
    return manual_review.pending_count()


@router.post("/api/review/news/{item_id}/dismiss", status_code=204, dependencies=_INVALIDATES_BADGE)
def api_dismiss_news_review(item_id: int, queued_ingestion_id: int | None = None):
    """Owner-only (auth_gate's prefix list): the owner dealt with an "à revoir" article. The line leaves the
    list either way; which move it was is what queued_ingestion_id says.

    Without it, the company is not a startup for this map -- a listed group, a fund. With it, the owner pasted
    the company's site and queued it, and the article waits on that ingestion_queue row until the worker can
    point it at the startup that comes out (migration 033). Either way match_state='dismissed', which is not
    hidden_at (that one says the CATEGORY was wrong)."""
    try:
        dismiss_news_review(item_id, queued_ingestion_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Base indisponible ({type(e).__name__}).")


class NewsCandidateConfirmation(BaseModel):
    """The owner's « C'est elle » on an "à revoir" article (migration 063): the startup the page showed as the
    near miss Jev refused. It is a confirmation, not a choice -- the server links it only if it IS the row's
    stored match_candidate_id."""
    startup_id: str = Field(min_length=1, max_length=100)


@router.post("/api/review/news/{item_id}/link", status_code=204, dependencies=_INVALIDATES_BADGE)
def api_link_news_candidate(item_id: int, confirmation: NewsCandidateConfirmation):
    """Owner-only (auth_gate's /api/review/ prefix): the owner confirmed the startup news.match_startup nearly
    matched and refused below MATCH_MIN_CONFIDENCE (migration 063). The bar is unchanged and nothing is linked
    automatically; this is the owner's answer, and it is the only way that candidate becomes a link.

    404 when the row or that candidate is gone (a page loaded before another pass rewrote it): the posted id is
    checked against the stored one in storage, so a client cannot name the startup an article is about. The
    link itself is the existing guarded write (link_unknown_news_item, match_state='unknown' only), so a row
    handled meanwhile is left alone -- 204 either way, the line has left the list.
    """
    from storage import link_news_item_to_its_candidate
    try:
        link_news_item_to_its_candidate(item_id, confirmation.startup_id.strip())
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Base indisponible ({type(e).__name__}).")


class ReviewStartupLink(BaseModel):
    """An existing admitted compspro startup selected from /review's search."""
    startup_id: str = Field(min_length=1, max_length=100)


@router.post("/api/review/news/{item_id}/link-startup", status_code=204, dependencies=_INVALIDATES_BADGE)
def api_link_review_startup(item_id: int, selection: ReviewStartupLink):
    """Owner-only direct link for a news_items row still in the visible review queue.

    storage re-checks the startup and queue context; the browser-provided id is only a hint.
    """
    from storage import link_review_news_item
    try:
        if link_review_news_item(item_id, selection.startup_id.strip()) is None:
            raise HTTPException(status_code=409, detail="La news n'est plus dans la file de revue.")
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Rattachement impossible ({type(e).__name__}).")


class CompanyDismissal(BaseModel):
    """The company the owner is setting aside, as /review showed it (migration 032). The key is in the path; the
    name travels in the body only to be stored readable."""
    name: str = Field(min_length=1)


@router.post("/api/review/company/{name_key}/dismiss", status_code=204, dependencies=_INVALIDATES_BADGE)
def api_dismiss_review_company(name_key: str, dismissal: CompanyDismissal):
    """Owner-only (auth_gate's /api/review/ prefix): the "×" on a line of "contreparties de rachat absentes".
    That queue is derived from the deals -- there is no row to mark -- so the refusal is stored by name and
    subtracted from the queue on the next read (migration 032). It hides the queue line and nothing else: the
    deal, its sources, the panel and the graph are untouched.

    502 when it cannot be written: a line that comes back on the next load must not look like one set aside."""
    from funding.homonyms import norm_name
    key = norm_name(name_key) or name_key.strip()
    if not key:
        raise HTTPException(status_code=400, detail="Société inconnue.")
    try:
        from storage import dismiss_review_company
        dismiss_review_company(key, dismissal.name.strip())
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Société non écartée ({type(e).__name__}).")


class FalseDeal(BaseModel):
    acquirer_key: str = Field(min_length=1, max_length=200)
    target_key: str = Field(min_length=1, max_length=200)
    acquirer_name: str | None = Field(default=None, max_length=300)
    target_name: str | None = Field(default=None, max_length=300)


class FalseDeals(BaseModel):
    deals: list[FalseDeal] = Field(min_length=1, max_length=50)


@router.post("/api/review/acquisitions/reject", status_code=204, dependencies=_INVALIDATES_BADGE)
def api_reject_review_acquisitions(request: Request, false_deals: FalseDeals):
    """Owner-only: the "✕ faux" on a line of "contreparties de rachat absentes" (Julien 2026-10-11). The deal is
    false, and usually already printed on the page of the side that IS on the map. Same verdict as the panel's
    "✕ faux" (rejected_acquisitions, migration 035), for every deal of the line: every reader subtracts it, so the
    line leaves this queue and the deal leaves the fiche, publish after publish. Not edit-mode gated, like the rest
    of /review (an owner-only page); the owner is re-checked here because this one changes a public page.

    502 when any of them cannot be written: a deal that comes back on the next load must not look like one removed."""
    user = getattr(request.state, "user", None)
    if not (user and user.get("is_owner")):
        raise HTTPException(status_code=403, detail="Accès réservé.")
    try:
        from storage import _client
        from funding import rejections
        client = _client()
        for d in false_deals.deals:
            rejections.reject(client, d.acquirer_key.strip(), d.target_key.strip(),
                              (d.acquirer_name or "").strip() or None, (d.target_name or "").strip() or None)
    except Exception as e:
        print(f"[review] false deals not rejected: {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=502, detail=f"Rachat non retiré ({type(e).__name__}).")


class ProtoNewsDismissal(BaseModel):
    """An article of "news de levée ou d'acquisition non rattachées", as /review showed it (migration 038).
    news_id is the news_items row behind a daily-watch line, absent on a funding_news one."""
    url: str = Field(min_length=1, max_length=2000)
    title: str | None = Field(default=None, max_length=1000)
    news_id: int | None = None


@router.post("/api/review/proto-news/dismiss", status_code=204, dependencies=_INVALIDATES_BADGE)
def api_dismiss_proto_news(request: Request, dismissal: ProtoNewsDismissal):
    """Owner-only: the "Ignorer" on a line of "news de levée ou d'acquisition non rattachées". That queue is
    derived (daily watch + funding_news, the latter rewritten with new ids by every publish), so the dismissal is
    stored on the article's normalised URL and headline (review_dismissed_news) and subtracted on every read --
    by the page and the badge alike. Re-checked here although auth_gate keeps /api/review/ to the owner: it WRITES.

    A daily-watch line is also the twin of a "news sans startup" row: that one is marked dealt with through the
    existing path (match_state='dismissed', as the add form does), best effort -- the row may already be linked
    or dismissed. hidden_at is NOT set: it says the watch's category was wrong and hides the article from the
    home page, which is not what "Ignorer" here means.

    502 when it cannot be written, the table not being there yet included: a line that comes back on the next
    load must not look like one set aside."""
    user = getattr(request.state, "user", None)
    if not (user and user.get("is_owner")):
        raise HTTPException(status_code=403, detail="Accès réservé.")
    from funding import review_dismissals
    from funding.news_rejections import url_key
    if not url_key(dismissal.url):
        raise HTTPException(status_code=400, detail="Article sans adresse.")
    try:
        review_dismissals.dismiss(None, dismissal.url.strip(), (dismissal.title or "").strip() or None)
    except Exception as e:
        print(f"[review] proto news {dismissal.url} not dismissed: {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=502, detail=f"News non ignorée ({type(e).__name__}).")
    if dismissal.news_id is not None:
        try:
            dismiss_news_review(dismissal.news_id)
        except ValueError:
            pass    # not waiting in "news sans startup" (linked, or already dealt with): nothing to mark
        except Exception as e:
            print(f"[review] twin news_items {dismissal.news_id} not marked: {type(e).__name__}: {e}", flush=True)


class QueuedCounterpartyPair(BaseModel):
    """One deal side the owner has just answered by pasting a company's site (migration 034)."""
    acquirer_key: str = Field(min_length=1)
    target_key: str = Field(min_length=1)
    side: str


class QueuedCounterparties(BaseModel):
    ingestion_id: int
    pairs: list[QueuedCounterpartyPair] = Field(min_length=1, max_length=50)


@router.post("/api/review/queued-counterparty", status_code=204, dependencies=_INVALIDATES_BADGE)
def api_queue_counterparty_decisions(queued: QueuedCounterparties):
    """Owner-only (auth_gate's /api/review/ prefix): the owner pasted a counterparty's site on /review, so this
    ingestion is going to answer those deals. The worker writes the decision when the startup exists (migration
    034), which is what stops the company coming back in "contreparties à confirmer" as a question about itself.

    204 even when nothing could be stored: the ingestion is already queued and must not be reported as failed
    because a follow-up did not stick. The pair simply shows up in the confirm queue, as it did before."""
    from funding import links
    pairs = [p.model_dump() for p in queued.pairs if p.side in links.SIDES]
    if not pairs:
        raise HTTPException(status_code=400, detail="Côté inconnu.")
    try:
        from storage import queue_counterparty_decisions
        queue_counterparty_decisions(queued.ingestion_id, pairs)
    except Exception as e:
        print(f"[review] counterparty decisions for ingestion {queued.ingestion_id} not queued: "
              f"{type(e).__name__}: {e}", flush=True)


class SiteProposalOutcome(BaseModel):
    """What the owner did with a site proposal (migration 031): the URL he actually submitted."""
    url: str = Field(min_length=1)


@router.post("/api/review/site/{name_key}", status_code=204, dependencies=_INVALIDATES_BADGE)
def api_site_proposal_outcome(name_key: str, outcome: SiteProposalOutcome):
    """Owner-only (auth_gate's /api/review/ prefix): record whether site_finder's proposal for this company is
    the site that just went into the queue. Same host = used; a different one = rejected, so the pass stops
    offering it on the next article that names the company.

    204 even when nothing was stored: the field is editable and most ingestions come from a site the owner
    pasted himself, with no proposal behind them. Failing here would fail a successful ingestion's follow-up."""
    from storage import get_site_candidates, mark_site_candidate_used, reject_site_candidate
    try:
        row = get_site_candidates([name_key]).get(name_key)
        if not row or row.get("state") != "proposed":
            return
        from urllib.parse import urlsplit

        from funding.homonyms import registrable
        raw = outcome.url.strip()
        host = urlsplit(raw if "//" in raw else "//" + raw).hostname or ""
        submitted = registrable(host)
        if submitted and submitted == registrable(row.get("domain") or ""):
            mark_site_candidate_used(name_key)
        else:
            reject_site_candidate(name_key)
    except Exception as e:
        print(f"[site finder] outcome for {name_key!r} not recorded: {type(e).__name__}: {e}", flush=True)


class CounterpartyDecision(BaseModel):
    """One answer from /review's "contreparties à confirmer" queue. The deal is named by its natural key, not by
    its row id: `acquisitions` is a projection funding/publish.py deletes and re-inserts, so the ids do not
    survive a publish while (acquirer_key, target_key) does."""
    acquirer_key: str = Field(min_length=1)
    target_key: str = Field(min_length=1)
    side: str
    startup_id: str | None = None


@router.post("/api/review/counterparty", status_code=204, dependencies=_INVALIDATES_BADGE)
def api_decide_counterparty(decision: CounterpartyDecision):
    """Owner-only (auth_gate's /api/review/ prefix): the owner looked at a deal whose counterparty is not linked
    to the map and said whether it is the startup of that name. startup_id set = "c'est elle", the company's own
    page then shows "(racheté par X)" and its node gets the graph marker; startup_id null = "homonyme", stored so
    the pair stops being proposed (migration 029 -- Cyera's Ryft is not the map's ryftpay.com).

    502 when the decision cannot be written, including the table not being there yet: unlike the reads, which
    degrade to "no decision", a confirmation that did not stick must not look like one that did."""
    from funding import links
    if decision.side not in links.SIDES:
        raise HTTPException(status_code=400, detail="Côté inconnu.")
    try:
        from storage import _client
        links.decide(_client(), decision.acquirer_key, decision.target_key, decision.side, decision.startup_id)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Décision non enregistrée ({type(e).__name__}).")
