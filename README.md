# Startup Intelligence Map

A pipeline that scrapes startup websites, classifies them into a sector/subsector taxonomy with an LLM, and automatically detects competitor relationships, visualized as an interactive graph.

## Why

Built out of frustration with how competitor-mapping is handled in existing tools like Pitchbook or Dealroom: competitors are usually static, manually-tagged lists rather than a living graph that updates as new companies enter the market. This project explores whether an LLM-driven classification and scoring pipeline can maintain that graph automatically.

## Screenshots

**Competitor graph**: every startup in the database, linked to its closest competitors:

![Graph overview](docs/screenshots/graph-overview.png)

**Startup detail** (AMI Labs): profile, taxonomy, and local competitor neighborhood:

![Startup detail](docs/screenshots/startup-detail.png)

## How it works

1. **Queue**: `POST /api/ingest` (or `main.py <url>` from the CLI) drops a row into `ingestion_queue` and returns immediately (`202`). A single in-process background worker (concurrency 1) consumes the queue so two ingests never race on the same domain; failed rows land in an "En attente" tab in the UI with per-row retry/dismiss.
2. **Scrape** (`main.py`): a light `httpx` fetch runs first; if the page looks JS-rendered or content-thin, it falls back to a full Playwright browser (which also waits out Vercel Security Checkpoints). Every outbound fetch goes through the SSRF guard (`net_security.py`). HTML is cleaned into markdown (boilerplate/nav-dense block stripping, paragraph dedup), and the startup's logo/favicon and LinkedIn URL are extracted from the raw HTML in the same pass. Logos are stored on Cloudflare R2; `favicon_tone.py` records which backdrop (light/dark) each favicon needs.
3. **Step 1 — extract** (`extractor.py`): Mistral pulls the free-text fields (name, country, description) from the cleaned text.
4. **Admission gate** (`admission.py`): one Jev question decides whether the company belongs in the base — `startup`, `established` (admitted, labelled) or a refusal (`agency`, `non_tech`, `forbidden`, `fraudulent`). Refused rows are hidden, never deleted; a refusal needs Jev confidence ≥ 0.8.
5. **Classify** (`pipeline_v3.py` on `taxonomy_v3.py`): TypeSafe AI's Jev answers closed questions — guardrails first (AI: builds / uses / none, which sets the `AI` tag; hardware vs. domain system), then sector → subsector → sub-subsector. It is the only classifier (the old Mistral v1 classifier and its `CLASSIFIER` switch were retired); `compspro_classification_v1_backup` holds the pre-switch snapshot.
6. **Embed** (`embeddings.py`): a `mistral-embed` vector is computed for the description, used to pre-filter the competitor-candidate pool before the (more expensive) scoring calls.
7. **Match competitors** (`competitor.py`): each candidate pair is judged by Jev on three questions asked in both directions and averaged (same core problem, same technology race — deep-tech sectors only — and same scope/segment/stage). Pairs that pass are stored as `direct` links (`scorer = jev_links`, `link_type = direct`) bidirectionally in `competitors`.
8. **News du jour** (`news.py`): a separate, startup-independent loop. The owner curates a list of media (`news.py --add`); a background pass every 30 min fetches each RSS/Atom feed, keeps articles from the last 7 days, and classifies them into **funding round**, **commercial partnership** or **acquisition** — nothing else is shown. The `NEWS_CLASSIFIER` switch picks the filter: `jev_all` (one Jev question per article, the default — measured at ~$0.017 per 1,000 articles, so roughly a cent a month for three media), `jev` (accent-insensitive regex rules as a pre-filter, then Jev on what they flagged: fewer calls, but an article the rules miss never reaches Jev) or `keywords` (rules only, no API call — the fallback when Jev is unavailable). Rejected articles are stored as `other`, which dedups the next pass and keeps a filter's misses auditable; `news.py --reclassify` re-runs a filter over what is already stored and reports every verdict it changes. The home page renders the day's items in a column left of the search bar, filterable by type, capped at 20, with a 7-day fallback. Each shown article is then pointed at the startup it is about (migration 028): known compspro names are matched against the article's own words, and each candidate is put to Jev as one closed question ("is this article about THIS company?"), which is what tells roundtreasury.com apart from "a Series A round" -- measured on the first 17 deal articles, every false candidate scored 0.00 and every clear true one 0.95+. An article whose subject is not in the base is left in the `unknown` state, the owner's "à revoir" list (`news.py --review`), since a funding round in a curated medium is exactly the signal that a startup is worth adding; `news.py --rematch` re-runs the matcher over stored rows the way `--reclassify` re-runs the filter. The `NEWS_MATCHER` switch picks `jev` (the default, ~1.3 cents a month), `names` (the match alone, free and wrong on ordinary-word names) or `off`. A **linked** article is no longer just a negative signal (migration 030): its card on the home page links to the startup's page, the article joins that page's press list, and if it announces a round it is extracted into a funding fact. The extraction (`news_facts.py`) does not re-implement anything — it builds the funding pipeline's own one-source `doc` out of the fetched article and runs it through `funding/extract.py` and `funding/postprocess.py` unchanged, so the entity check, the rumour/partnership guards and the confidence rule are the ones every other fact in the base came from. The three watched media are `trusted` in `sources_whitelist.json`, and one trusted full text is a `confirmed` fact — which is why the article is fetched rather than read from the feed's summary. A round the article merely recalls in passing (dated more than 60 days before it) is kept as `probable` instead: that is where a single article is weakest, and it is what produced the one wrong fact of the first live batch (an October 2026 article's "en février dernier" resolved to 2025-02, a year off the Series D the base already held). These rounds carry `origin='veille'` because the local SQLite store does not know them; `funding/publish.py` leaves them standing and retracts one when a publish brings the same round in from the pipeline (`funding/store._match_round` decides, the same test the store recognises its own rounds with). Off unless `NEWS_FACTS=1` — it spends on Mistral, measured at $0.0065 for 16 articles.
9. **Visualize** (`graph_app.py`): a FastAPI app serves the graph UI — search, per-startup detail with its competitor neighborhood, the ingestion queue's live status, and a guided tour on first login.
10. **Investor pages** (`investors.py`, `investor_links.py`): the owner picks or creates a row in the existing (name-only, 7k+) `investors` table and pastes a website; the app scrapes it for LinkedIn + favicon only (`main.scrape()`, `favicon_tone.py` — no Mistral/Jev call) and mints a `/investor/{slug}` page showing the firm's portfolio/latest rounds/news, built from the existing `round_investors`→`funding_rounds`→`compspro` chain, no new fact table. `investor_links.py` layers the owner's merge decisions ("a16z" is the same firm as "Andreessen Horowitz", or one of its subfund vehicles) on top, keyed on the funding pipeline's stable `canonical_key` so they survive a publish that rewrites `investors`; `/admin/investors` surfaces the backlog of investors cited in rounds but not yet enriched (`unenriched_investors()`/`unenriched_investor_investments()` RPCs), and lets the owner exclude non-investor noise or dismiss false merge suggestions.
11. **Portfolio exit tracking** (`portfolio/`): a read-only VPS crawler (`crawl.py`, `parse.py`, `runner.py`) walks a fund's own portfolio page (no DB, scheduler or LLM access) and writes a bounded JSON artifact; `match.py` proposes conservative startup identities for each entry. The validated artifact is only ever applied with an explicit `--write` run of `observation_writer.py`, which upserts `portfolio_observations` (is the startup present/absent on the fund's page) and `portfolio_exit_observations` (a fund-declared exit/acquisition, optionally linked to an existing `compspro` fiche) — both reviewed by the owner (`review_status`) before they show on an investor's page as a portfolio entry or exit tile.

Every Mistral and Jev call is retried with exponential backoff on transient errors (`retry.py`) and logged with token counts + estimated cost (`api_call_log`, priced by `pricing.py`, surfaced on `/admin`).

## API surface

| Route | Purpose |
|---|---|
| `POST /api/signup`, `/api/login`, `/api/logout` | Email/password auth (signup needs an invite token; login is rate-limited) |
| `GET/POST /api/invites`, `POST /api/invites/{id}/revoke` | Owner: create/list/revoke single-use invite links |
| `GET /api/users`, `POST /api/users/{id}/reset-link`, `POST /api/reset-password` | Owner-generated password reset links, and the reset itself |
| `POST /api/onboarding/done` | Marks the first-login tour as seen |
| `GET /api/search` | Search startups by name |
| `POST /api/ingest` | Queue a URL for ingestion (`202`, async) |
| `GET /api/ingestion-queue`, `/summary`, `POST .../retry`, `.../mark-seen`, `DELETE .../{id}` | Queue status, manual retry/dismiss of failed rows |
| `GET /api/graph/all`, `/api/graph/{domain}` | Full graph / one startup's competitor neighborhood |
| `GET /api/news`, `POST /api/news/{id}/hide` | The day's (or week's) funding/partnership/acquisition articles; owner-only dismissal of a false positive |
| `GET /api/dashboard` | Owner-only usage & Mistral cost stats |
| `POST /api/me/edit-mode` | Owner-only "Mode édition" switch, stored on the account (`users.edit_mode`): dark theme + the owner's edit controls while on |
| `GET /api/startups/{domain}/edit-state`, `POST /api/startups/{domain}/linkedin` | Owner in edit mode: set/clear a startup's LinkedIn page, then locked against the pipeline (`compspro.manual_fields`) |
| `GET /`, `/graph`, `/startup/{domain}`, `/login`, `/invite/{token}`, `/reset/{token}`, `/admin`, `/invites` | Server-rendered pages |

## Data model

Schema migrations are not included in this public mirror. Core tables: `compspro` (one row per startup: description, taxonomy tags, `taxonomy_version`, `ai_usage`/`tags`, `admission`, embedding, logo/LinkedIn URLs, `favicon_bg`, `manual_fields` = columns the owner set by hand, which ingestion and backfills never overwrite), `competitors` (bidirectional scored links with `scorer`/`link_type`, `active` flag for soft-delete), `ingestion_queue` (async queue with status/retry/dedup-by-domain), `users` (bcrypt password hashes, session-based auth, `onboarded_at`), `invites` and `password_resets` (single-use tokens), `api_call_log` (per-call Mistral/Jev token/cost tracking), `quality_review_log` (audit trail for retroactive data corrections), `competitor_review_queue` (borderline pairs from the older single-question Jev scorer, 2026-09-17→24; not fed by the current scorer and no review UI yet), `sector_shadow_log` and `compspro_classification_v1_backup` (v3 switch audit/rollback). `site_candidates` (migration 031: one proposed website per company name waiting on `/review`, with the evidence it was found on and whether the owner used it), `news_sources` (the curated media and their feed URLs) and `news_items` (one row per article seen, with its category, the filter that decided it, and `hidden_at` for a dismissed false positive). Every table has Row Level Security enabled with zero policies by design (service_role only).

Investor pages (migrations 042→079), hand-maintained and never touched by `funding/publish.py`'s rewrite of the `investors` projection: migration 042 adds `linkedin_url`/`favicon_url`/`favicon_bg`/`thesis`/`slug`/`enriched_at` columns directly on `investors` (populated by `investors.py`'s scrape-for-LinkedIn-and-favicon-only, zero Mistral/Jev cost); `investor_links` and `investor_link_dismissed` (043) are the owner's merge/subfund decisions, keyed on the pipeline's own `canonical_key` so they survive a publish that deletes and re-inserts `investors` rows; `investor_exclusions` (054) reversibly hides textual non-investor identities from the enrichment admin; `investor_alias_contexts` (071) is an owner-only citation note on a same-linked business-angel alias; `investor_round_attributions` (079) stores owner-approved investor-to-round reattributions by stable round fingerprint, reapplied after every publish. `unenriched_investors()` and `unenriched_investor_investments()` (046, 053) are read-side Postgres functions backing the `/admin/investors` backlog, replacing a Python aggregation PostgREST's 1000-row cap silently truncated.

Portfolio tracking, independent sidecars never fed by the funding pipeline: `portfolio_observations` (058, read by `portfolio/crawl.py`+`parse.py`+`runner.py`'s read-only VPS crawl of a fund's own portfolio page) records per-startup presence/absence with a source URL and evidence hash; `portfolio_exit_observations` (072, repaired from a pre-existing live table; `startup_id` link added in 074) records source-backed exits (acquisitions) a fund declares, optionally pointed at an existing `compspro` fiche; both carry a `review_status` the owner moves through manually, and neither ever creates a `compspro` identity on its own. `observation_writer.py` is the only writer, gated behind an explicit `--write` flag on an already-validated dry-run artifact.

`funding_valuations` (073): confirmed, source-attested company valuations independent from funding rounds, with the same `confidence`/`retracted_at`/source-provenance shape as `funding_rounds` (and a `valuation` fact type added to `funding_fact_sources`); rewritten by `funding/publish.py` on every publish, unlike the investor sidecars above.

## Access & demo mode

`graph_app.py` is gated behind email/password auth (`auth.py`), sessions via a signed httponly cookie. Signup is invite-only: the owner generates single-use links (valid 7 days) from `/invites`, and `/invite/{token}` is the only way to reach the signup form. The owner account (`OWNER_EMAIL`, created via `seed_owner.py`) gets access to `/admin`, an owner-only dashboard (`dashboard.py`) showing usage stats and Mistral/Jev API cost tracking (`pricing.py`), and can generate a password reset link for any user from `/invites` (single use, valid 24 h) — there is no email-based reset. A "Mode édition" switch in the owner's page headers (persisted on his account) turns the site dark and shows his edit controls (reject a wrong deal or news item, edit a startup's LinkedIn); switched off, he sees exactly what members see. New users get a guided tour on first login.

## Stack

Python · Mistral (Step 1 extraction) · TypeSafe AI "Jev" (admission, v3 classification, competitor scoring) · Supabase Postgres (storage) · Cloudflare R2 (logos) · FastAPI + Starlette sessions (graph UI, auth) · lxml (news feeds) · Playwright / Trafilatura (scraping) · Tenacity (retry/backoff) · Pytest (tests)

## Scope of this repo

This is a **public read-only mirror**, auto-synced from the private deployment repo. The classification/matching internals (`taxonomy.py`, `taxonomy_v3.py`, `funding/`) and the DB migrations are proprietary and omitted here, so a few imports in the remaining files won't resolve standalone — this mirror is for reading the architecture, not running it.

## Workflow

Single source of truth: work only in this repo.

- `git push` to `main` deploys to the VPS (GitHub Actions, `.github/workflows/deploy.yml`).
- This public mirror is regenerated from `main` on every push (squashed, strategic parts stripped).

## Runner VPS portfolios (lecture seule)

Le canary lit uniquement un scope JSON/CSV fourni par fichier et écrit un artefact JSON local ; il n'a aucun accès Supabase/DB, aucun scheduler et aucun appel Mistral/Jev. Contrat et commande VPS exacte : documentation interne, non incluse dans ce miroir public.

## Running it

```bash
pip install -r requirements.txt
cp .env.example .env   # fill in MISTRAL_API_KEY, TYPESAFE_API_KEY, SUPABASE_URL, SUPABASE_KEY,
                        # SESSION_SECRET_KEY, OWNER_EMAIL and R2_*

# (schema migrations are not included in this public mirror)

python seed_owner.py                 # one-time: create the owner account (then invite others from /invites)
python main.py https://startup.com   # add a startup
python graph_app.py                  # launch the graph UI → http://localhost:8000, log in with the owner account

python news.py --add "Maddyness" https://www.maddyness.com/feed/   # curate the media behind the home page's news section
python news.py --refresh                                           # fetch + classify now (graph_app also does this every 30 min)
python news_facts.py --queue                                       # linked funding articles waiting to become rounds
python news_facts.py --run --dry-run                               # what that would cost, calling nothing
python news_facts.py --run                                         # extract them (needs NEWS_FACTS=1 to run on its own)

python site_finder.py --queue                                      # companies on /review with no site proposed yet
python site_finder.py --dry-run                                    # fetch and score the articles, call nothing; lists the FinSMEs names --run would queue
python site_finder.py --run                                        # ... and ask Jev, store the proposals, queue the certain ones (--no-auto: propose only)
```

Run the test suite with `python -m pytest -q` (no network or DB needed): auth, invites and password resets, sessions and rate limiting, SSRF guard and asset headers, storage and ingestion-queue scoping, extraction, pipeline v3 and taxonomy v3, the admission gate and competitor links, and the news filter, feed parsing and `/api/news`. The root `conftest.py` applies offline guards to the entire suite.

## Dashboard cost snapshot rollout (migrations 059–060)

Migrations `059_api_call_log_dashboard_snapshot.sql` and
`060_api_call_log_dashboard_jev_family_pricing.sql` are additive and reversible.
Migration 059 adds one service-role-only singleton snapshot table, the snapshot
RPCs, and the private `dashboard_effective_cost_usd(...)` helper. Migration 060
replaces only the legacy `api_call_log_dashboard(bigint[])` function body so both
RPC paths use the same `pricing.py` rules: exact Mistral prices, and $0.042/M input
tokens with $0 output for every model matching `jev-%`. Unknown models retain their
stored `cost_usd`.

This can change historical dashboard amounts for Jev rows that were previously
underpriced, but never updates, deletes, or inserts into `api_call_log`. The only
intentional write is replacement of the singleton snapshot row during an explicit
refresh. No trigger or `pg_cron` schedule is installed. The HTTP reader first tries
`api_call_log_dashboard_snapshot(bigint[])`; when migration 059 is absent, no
snapshot exists, or its payload is incomplete, `storage.py` calls the legacy oracle.
SQL failures remain errors; they are not converted to zero costs.

Operational order for a future rollout (the live database currently stops at 058):

1. Apply migration 059 after migrations 049–058.
2. Apply migration 060 after 059; do not skip 059 because 060 calls its private
   pricing helper. Both migrations preserve the service-role-only,
   `SECURITY INVOKER`, `search_path = public` function contracts.
3. Run `refresh_api_call_log_dashboard_snapshot()` explicitly with the service-role
   connection during a controlled validation window. Re-running it replaces the
   singleton row and increments its version; it does not add a synchronous write
   to `log_api_call()`.
4. Compare the snapshot response with the now-aligned legacy
   `api_call_log_dashboard` RPC, including totals, UTC `by_day`, Europe/Paris
   historical series, `calls` in each non-empty daily series, and the recent
   ingestion IDs passed to both RPCs. Investigate any difference before switching
   on a scheduler.
5. Only after comparison and an observed refresh duration are satisfactory, decide
   whether to schedule periodic refreshes. The intended schedule is deliberately
   left inactive here; if `pg_cron` is used, review and enable an explicit statement
   such as the following separately:

   ```sql
   -- select cron.schedule('smap-dashboard-cost-snapshot', '*/10 * * * *',
   --   $$select public.refresh_api_call_log_dashboard_snapshot();$$);
   ```

The legacy RPC remains the fallback/oracle until the snapshot path has been
validated against the live data; after migration 060 it shares the same pricing
helper rather than carrying a duplicated Jev CASE.

## Key modules

| File | Role |
|---|---|
| `extractor.py` | Step 1 extraction (Mistral), admission gate, then v3 classification |
| `pipeline_v3.py` | v3 classification: Jev guardrails + sector/subsector/sub-subsector |
| `taxonomy_v3.py` | Current 3-level taxonomy (production) |
| `taxonomy.py` | Base taxonomy data `taxonomy_v3.py` is built from |
| `admission.py` | Admission gate after Step 1 |
| `competitor.py` | Competitor scoring (three questions, both directions) and relationship saving |
| `embeddings.py` | `mistral-embed` vectors for the legacy v1 `compare()` pre-filter (no longer computed at ingestion) |
| `storage.py` | Supabase read/write helpers, ingestion queue, invites/resets, cost logging |
| `news.py` | Curated media's RSS/Atom feeds, the funding/partnership/acquisition filter, and the `--add`/`--list`/`--refresh` CLI |
| `news_facts.py` | Turns a linked funding article into a round, through the funding pipeline's own extraction |
| `site_finder.py` | Finds the site of a company `/review` names, in the article that reported it (FinSMEs through Google News, read by headless Chromium), so the queue's field arrives filled -- and queues the ingestion itself when the site is certain (Jev >= 0.9 or FinSMEs's exact-name link; `SITE_FINDER_AUTO_ADD=0` turns that off) |
| `favicon_tone.py` | Light/dark backdrop detection for favicons |
| `net_security.py` | SSRF guard for every outbound fetch |
| `rate_limit.py` | In-process sliding-window limiter for `/api/login` |
| `retry.py` | Shared Mistral retry/backoff predicate |
| `graph_app.py` | FastAPI app entry point: builds the app, registers the middleware, includes the routes from `web/` |
| `web/` | The app itself: `routes/` (API and pages, one APIRouter per area), `templates/` (the pages' inline HTML/CSS/JS), `middleware.py` (auth gate, asset headers, gzip), `background.py` (ingestion worker, news refresher) |
| `auth.py` | Email/password auth, invite and reset tokens |
| `dashboard.py` | Owner-only usage and API cost aggregation |
| `pricing.py` | Mistral and Jev pricing used for cost tracking |

## Ops tooling

A handful of one-off/maintenance scripts round out the repo: `audit_stale_competitors.py` flags competitor pairs whose companies have drifted apart taxonomically, `backfill_competitors.py` / `backfill_embeddings.py` / `backfill_linkedin_urls.py` retroactively fill in data for rows added before a given feature existed, `reprocess_list.py` re-runs the pipeline on an explicit list of startups, and `diagnose_scraping.py` inspects why a given URL scraped poorly. `recompute_competitors_c.py` rescores competitor links with the multi-question scorer and compares link rules (report first, `--apply` writes) and `taxonomy_diagnostic.py` shows where the taxonomy gets in Jev's way — all read-only unless told otherwise. Each is a standalone CLI script with its own `--dry-run` where relevant.

