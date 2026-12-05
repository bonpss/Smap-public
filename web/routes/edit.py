"""The owner's edit mode endpoints (web/edit_mode.py): the switch itself and the first editable field, LinkedIn.

Every route re-checks on the server: the owner for the switch, the owner IN EDIT MODE for anything that edits data.
auth_gate also keeps /api/me/ and /api/startups/ to the owner (web/middleware.py); checked again here because they
write.
"""
import asyncio
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, StrictBool

import storage
from web import edit_mode
import net_security

router = APIRouter()
_REROLL_TASKS: set[asyncio.Task] = set()

MIGRATION_MISSING = "Mode édition indisponible : la migration 039 n'est pas appliquée."


class EditModeSwitch(BaseModel):
    on: StrictBool


@router.post("/api/me/edit-mode", status_code=204)
def api_set_edit_mode(request: Request, switch: EditModeSwitch):
    """Owner-only: turn edit mode on or off, on the account (users.edit_mode), so it holds on every device until he
    turns it off. 502 when it cannot be stored -- the page then stays as it was rather than pretend."""
    edit_mode.require_owner(request)
    uid = request.state.user.get("id")
    try:
        storage.set_user_edit_mode(uid, switch.on)
    except Exception as e:
        print(f"[edit_mode] set {switch.on} for user {uid}: {type(e).__name__}: {e}", flush=True)
        if storage.is_missing_column(e, "edit_mode"):
            raise HTTPException(status_code=502, detail=MIGRATION_MISSING)
        raise HTTPException(status_code=502, detail=f"Mode édition non enregistré ({type(e).__name__}).")
    edit_mode.remember(uid, switch.on)
    return Response(status_code=204)


# ── LinkedIn ─────────────────────────────────────────────────────────────────
_LINKEDIN_KINDS = ("company", "school", "showcase", "in")
_HOST_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")
_SLUG = re.compile(r"^[^\s/?#]+$")


def normalize_linkedin_url(raw: str) -> str | None:
    """The owner's input -> the URL to store, None to clear it (empty input). Raises ValueError with the French
    reason otherwise. Accepted: https, on linkedin.com or one of its subdomains (www., fr., ...), with a
    /company/, /school/, /showcase/ or /in/ path naming something. Query and fragment are dropped (tracking)."""
    s = (raw or "").strip()
    if not s:
        return None
    if len(s) > 300:
        raise ValueError("URL trop longue.")
    if any(ch.isspace() for ch in s):
        raise ValueError("L'URL ne doit pas contenir d'espace.")
    try:
        u = urlsplit(s)
        port = u.port
    except ValueError:
        raise ValueError("URL invalide.")
    if u.scheme.lower() != "https":
        raise ValueError("L'URL doit commencer par https://")
    host = (u.hostname or "").lower().rstrip(".")
    if u.username is not None or u.password is not None or port is not None:
        raise ValueError("URL invalide.")
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        raise ValueError("L'URL doit être sur linkedin.com.")
    if not all(_HOST_LABEL.match(label) for label in host.split(".")):
        raise ValueError("URL invalide.")
    parts = [p for p in u.path.split("/") if p != ""]
    if len(parts) < 2 or parts[0].lower() not in _LINKEDIN_KINDS or not _SLUG.match(parts[1]):
        raise ValueError("Il faut une page /company/, /school/, /showcase/ ou /in/ (ex. "
                         "https://www.linkedin.com/company/nom-de-la-societe/).")
    if any(p in (".", "..") for p in parts):
        raise ValueError("URL invalide.")
    return f"https://{host}{u.path}"


class LinkedInEdit(BaseModel):
    url: str = Field(max_length=2000)


@router.get("/api/startups/{domain}/edit-state")
def api_startup_edit_state(domain: str, request: Request):
    """Owner in edit mode: what the panel needs to show a field as set by hand."""
    edit_mode.require_edit(request)
    try:
        state = storage.get_startup_edit_state(domain)
    except Exception as e:
        print(f"[edit_mode] edit-state {domain}: {type(e).__name__}: {e}", flush=True)
        raise HTTPException(status_code=502, detail=MIGRATION_MISSING if storage.is_missing_column(
            e, storage.MANUAL_FIELDS_COLUMN) else f"Lecture impossible ({type(e).__name__}).")
    if state is None:
        raise HTTPException(status_code=404, detail="Startup inconnue.")
    return state


@router.post("/api/startups/{domain}/linkedin", status_code=204)
def api_set_linkedin(domain: str, request: Request, edit: LinkedInEdit):
    """Owner in edit mode: set (or clear, with an empty url) a startup's LinkedIn page, and lock it against the
    pipeline (compspro.manual_fields, migration 039). 400 on an invalid URL, 404 on an unknown domain, 502 when it
    cannot be written. 204: the panel then reads the stored value back from /edit-state, without a page reload."""
    edit_mode.require_edit(request)
    try:
        value = normalize_linkedin_url(edit.url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    try:
        saved = storage.set_manual_field(domain, "linkedin_url", value)
    except Exception as e:
        print(f"[edit_mode] linkedin {domain}: {type(e).__name__}: {e}", flush=True)
        if storage.is_missing_column(e, storage.MANUAL_FIELDS_COLUMN):
            raise HTTPException(status_code=502, detail=MIGRATION_MISSING)
        raise HTTPException(status_code=502, detail=f"LinkedIn non enregistré ({type(e).__name__}).")
    if saved is None:
        raise HTTPException(status_code=404, detail="Startup inconnue.")
    return Response(status_code=204)


# ── Complete startup reroll ────────────────────────────────────────────────────

def _reroll_task_done(task: asyncio.Task) -> None:
    _REROLL_TASKS.discard(task)
    if not task.cancelled():
        task.exception()


def _reroll_owner(request: Request) -> int:
    edit_mode.require_edit(request)
    owner_id = request.state.user.get("id")
    if isinstance(owner_id, bool) or not isinstance(owner_id, int):
        raise HTTPException(status_code=403, detail="Compte propriétaire invalide.")
    return owner_id


def _reroll_ajax(request: Request) -> None:
    if request.headers.get("x-requested-with") != "XMLHttpRequest":
        raise HTTPException(status_code=403, detail="Requête non autorisée.")


def _public_reroll_run(row: dict) -> dict:
    public = {key: row.get(key) for key in
              ("id", "domain", "startup_id", "status", "baseline_snapshot", "candidate_results",
               "created_at", "updated_at", "expires_at", "error_code")}
    raw_candidates = public["candidate_results"]
    if raw_candidates is None:
        candidates = []
    elif not isinstance(raw_candidates, list):
        raise HTTPException(status_code=502, detail="Reroll indisponible (données de revue invalides).")
    else:
        candidates = raw_candidates
    if any(not isinstance(candidate, dict) for candidate in candidates):
        raise HTTPException(status_code=502, detail="Reroll indisponible (données de revue invalides).")
    public["candidate_results"] = [dict(candidate) for candidate in candidates]
    funding = [candidate for candidate in public["candidate_results"] if candidate.get("kind") == "funding"]
    prepared = []
    for candidate in funding:
        candidate_data = candidate.get("candidate")
        if not isinstance(candidate_data, dict):
            raise HTTPException(status_code=502, detail="Reroll indisponible (données de revue invalides).")
        candidate["candidate"] = dict(candidate_data)
        raw_rounds = candidate_data.get("funding_rounds")
        if raw_rounds is not None and not isinstance(raw_rounds, list):
            raise HTTPException(status_code=502, detail="Reroll indisponible (données de revue invalides).")
        candidate_rounds = raw_rounds or []
        if any(not isinstance(round_, dict) for round_ in candidate_rounds):
            raise HTTPException(status_code=502, detail="Reroll indisponible (données de revue invalides).")
        candidate_rounds = [dict(round_) for round_ in candidate_rounds]
        candidate["candidate"]["funding_rounds"] = candidate_rounds
        for round_ in candidate_rounds:
            raw_sources = round_.get("sources")
            if raw_sources is not None and not isinstance(raw_sources, list):
                raise HTTPException(status_code=502, detail="Reroll indisponible (données de revue invalides).")
            sources = raw_sources or []
            if any(not isinstance(source, dict) for source in sources):
                raise HTTPException(status_code=502, detail="Reroll indisponible (données de revue invalides).")
            refs = [{"url": source.get("url"), "evidence_quote": source.get("evidence")}
                    for source in sources if source.get("url")]
            prepared.append((round_, refs))
    if funding and not public["startup_id"]:
        raise HTTPException(status_code=502, detail="Reroll indisponible (identifiant de startup absent).")
    if funding:
        from funding.round_rejections import active_verdicts, round_matches_verdict
        verdicts = active_verdicts(storage._client(), public["startup_id"])
        for round_, refs in prepared:
            round_["owner_rejected"] = any(
                round_matches_verdict(dict(round_, startup_id=public["startup_id"]), refs, verdict)
                for verdict in verdicts)
    from funding.rounds import infer_missing_series
    for candidate in funding:
        # Same read-time deduction as the fiche (funding/panel.py), on copies: the stored candidate and the
        # owner-verdict fingerprints above keep the source labels; the review only shows what the fiche will show.
        confirmed = [r for r in candidate["candidate"]["funding_rounds"]
                     if r.get("confidence") == "confirmed" and isinstance(r.get("round_type"), str)]
        for round_, shown in zip(confirmed, infer_missing_series([dict(r) for r in confirmed])):
            if shown.get("type_inferred"):
                round_["inferred_type"] = shown["round_type"]
    return public


@router.post("/api/startups/{domain}/reroll", status_code=202)
async def api_startup_reroll(domain: str, request: Request):
    """Owner in edit mode: immediately run every candidate pipeline into durable review state, without live writes."""
    owner_id = _reroll_owner(request)
    _reroll_ajax(request)
    normalized = storage.normalize_domain(domain)
    if not normalized:
        raise HTTPException(status_code=404, detail="Startup inconnue.")
    try:
        active = storage.list_active_startup_reroll_runs(normalized, owner_id)
        if active:
            raise HTTPException(status_code=409, detail={"message": "Un reroll est déjà ouvert.",
                                                        "run_id": active[0].get("id"),
                                                        "status": active[0].get("status")})
        rows = storage._execute(storage._client().table("compspro").select("*")
                                .eq("domain", normalized).limit(1)).data or []
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Reroll indisponible ({type(exc).__name__}).")
    if not rows:
        raise HTTPException(status_code=404, detail="Startup inconnue.")
    startup = rows[0]
    stored_url = (startup.get("website") or "").strip()
    try:
        parsed = urlsplit(stored_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or storage.normalize_domain(stored_url) != normalized:
            stored_url = f"https://{normalized}"
        await asyncio.to_thread(net_security.assert_safe_url, stored_url)
    except net_security.UnsafeURLError:
        raise HTTPException(status_code=400, detail="Le site enregistré n'est pas une URL publique sûre.")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Vérification du site impossible ({type(exc).__name__}).")
    profile_fields = ("id", "domain", "name", "website", "description", "sector", "subsector",
                      "sub_subsectors", "country", "founding_year", "linkedin_url", "logo_url",
                      "flaticon_url", "favicon_bg", storage.MANUAL_FIELDS_COLUMN)
    profile = {key: startup.get(key) for key in profile_fields}
    try:
        baseline = {"profile": profile, "source_url": stored_url,
                    "competitors": storage.get_known_competitors(startup["id"]),
                    "funding_rounds": storage.get_startup_funding_rounds(startup["id"])}
        run = storage.create_startup_reroll_run(normalized, startup["id"], owner_id, baseline)
    except Exception as exc:
        try:
            active = storage.list_active_startup_reroll_runs(normalized, owner_id)
            if active:
                raise HTTPException(status_code=409, detail={"message": "Un reroll est déjà ouvert.",
                                                            "run_id": active[0].get("id"),
                                                            "status": active[0].get("status")})
        except HTTPException:
            raise
        except Exception:
            pass
        raise HTTPException(status_code=502, detail=f"Création du reroll impossible ({type(exc).__name__}).")
    import startup_reroll
    task = asyncio.create_task(startup_reroll.build_candidate(run["id"], normalized, owner_id))
    _REROLL_TASKS.add(task)
    task.add_done_callback(_reroll_task_done)
    return {"run_id": run["id"], "status": run.get("status", "pending")}


@router.get("/api/startups/{domain}/reroll/active")
def api_active_startup_reroll(domain: str, request: Request):
    """Read the current user's active reroll without exposing it to members or other owners."""
    owner_id = _reroll_owner(request)
    try:
        rows = storage.list_active_startup_reroll_runs(domain, owner_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Reroll indisponible ({type(exc).__name__}).")
    return {"runs": [_public_reroll_run(row) for row in rows]}


@router.get("/api/startups/{domain}/reroll/{run_id}")
def api_startup_reroll_status(domain: str, run_id: str, request: Request):
    """Read one run, scoped again to its exact domain and owner."""
    owner_id = _reroll_owner(request)
    try:
        row = storage.get_startup_reroll_run(run_id, domain, owner_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Reroll indisponible ({type(exc).__name__}).")
    if row is None:
        raise HTTPException(status_code=404, detail="Reroll introuvable.")
    return _public_reroll_run(row)


@router.post("/api/startups/{domain}/reroll/{run_id}/reject", status_code=204)
def api_reject_startup_reroll(domain: str, run_id: str, request: Request):
    """Discard a review candidate without touching the startup's existing facts."""
    owner_id = _reroll_owner(request)
    _reroll_ajax(request)
    try:
        row = storage.update_startup_reroll_run(run_id, domain, owner_id, "review", "rejected")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Rejet du reroll impossible ({type(exc).__name__}).")
    if row is None:
        raise HTTPException(status_code=409, detail="Le reroll n'est plus en attente de revue.")
    return Response(status_code=204)


class RerollAccept(BaseModel):
    # Each JSON value is an existing funding_rounds id, "new", or "skip" (leave that candidate round out entirely).
    round_decisions: dict[str, int | str] = Field(default_factory=dict)


def _validate_round_decisions(raw: dict[str, int | str]) -> dict[int, int | str]:
    decisions = {}
    for key, value in raw.items():
        try:
            index = int(key)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Les index de ronde doivent être des entiers.")
        if index < 0:
            raise HTTPException(status_code=400, detail="Les index de ronde doivent être positifs.")
        if value != "new" and value != "skip":
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="Chaque décision est 'new', 'skip' ou l'id d'une ronde existante.")
        decisions[index] = value
    return decisions


@router.post("/api/startups/{domain}/reroll/{run_id}/accept", status_code=202)
async def api_accept_startup_reroll(domain: str, run_id: str, request: Request, accept: RerollAccept):
    """Owner in edit mode: apply the reviewed candidate additively, in resumable stages. Nothing existing
    is deleted; a funding round's fate is the owner's explicit decision (existing round id, or 'new')."""
    owner_id = _reroll_owner(request)
    _reroll_ajax(request)
    round_decisions = _validate_round_decisions(accept.round_decisions)
    import startup_reroll_apply
    import competitor
    from funding import reroll_apply as funding_reroll_apply

    def validate_funding(startup_id, funding_candidate, decisions):
        funding_reroll_apply.validate(startup_id, funding_candidate, decisions)

    def apply_profile(startup_id, candidate_domain, profile):
        storage.apply_startup_reroll_profile(startup_id, candidate_domain, profile)

    def apply_competitors(startup_id, profile, competitors):
        competitor.save_links({"id": startup_id, "name": profile.get("name")}, competitors)

    def apply_funding(startup_id, funding_candidate, decisions):
        funding_reroll_apply.apply(storage._client(), startup_id, funding_candidate, decisions,
                                   run_id=run_id, domain=domain, owner_user_id=owner_id)

    try:
        result = await startup_reroll_apply.apply(
            run_id, domain, owner_id, round_decisions,
            validate_funding=validate_funding, apply_profile=apply_profile,
            apply_competitors=apply_competitors, apply_funding=apply_funding,
        )
    except startup_reroll_apply.RerollApplyConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        print(f"[reroll] accept {run_id} ({domain}) failed mid-stage: {type(exc).__name__}: {exc}", flush=True)
        raise HTTPException(status_code=502, detail="Application du reroll interrompue ; relance possible sans perte.")
    return {"run_id": result.get("id", run_id), "status": result.get("status", "accepted")}
