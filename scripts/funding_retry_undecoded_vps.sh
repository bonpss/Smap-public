#!/bin/sh
# Tracebit (store SQLite du service, alimenté par le hook FUNDING_ON_INGEST) : relance la source pulse2.com dont le
# lien Google News n'avait pas été décodé, puis republie CETTE startup seulement.
#
#   sudo -u smap sh /opt/smap/app/scripts/funding_retry_undecoded_vps.sh          # dry (défaut) : 0 écriture, 0 Mistral
#   sudo -u smap sh /opt/smap/app/scripts/funding_retry_undecoded_vps.sh apply    # refetch + extraction + store + publish
#
# Collé dans un shell au lieu d'être lancé comme fichier, $1 disparaît : faire `set -- apply` avant de recoller.
# Comptages en lecture seule d'abord ; abandon si FUNDING_DB/FUNDING_CACHE_DIR manquent ou si la startup n'est pas
# dans le store. Ni catchup, ni run, ni publish global : `funding.cli targeted --startup-id <UUID> --refetch`.
MODE="${1:-dry}"
cd /opt/smap/app || exit 1
MODE="$MODE" exec /opt/smap/venv/bin/python - <<'PY'
import glob, json, os, sqlite3, sys
from dotenv import load_dotenv
load_dotenv("/opt/smap/.env")                 # before importing funding: config.CACHE_DIR reads FUNDING_CACHE_DIR

MODE = os.environ.get("MODE", "dry")
SID = "5cce772a-e338-41f3-83a0-e8e953d83f7d"  # Tracebit, tracebit.com, round 10868 (USD 25M, 2026-03-17)
MAX_COST = "0.02"
if MODE not in ("dry", "apply"):
    sys.exit(f"ABORT: mode {MODE!r} inconnu (dry | apply)")
db, cache = os.environ.get("FUNDING_DB", ""), os.environ.get("FUNDING_CACHE_DIR", "")
if not db or not os.path.isfile(db):
    sys.exit(f"ABORT: FUNDING_DB absent ({db!r}) -- jamais de store vide créé à la volée")
if not cache or not os.path.isdir(cache):
    sys.exit(f"ABORT: FUNDING_CACHE_DIR absent ({cache!r})")


def counts():
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        one = lambda sql: ro.execute(sql, (SID,)).fetchone()[0]
        return {"checks": one("select count(*) from funding_checks where startup_id=?"),
                "levées_actives": one("select count(*) from funding_rounds where startup_id=? and retracted_at is null"),
                "news": one("select count(*) from funding_news where startup_id=?")}
    finally:
        ro.close()


before = counts()
print(f"store {db} (lecture seule) avant : {before}")
if before["checks"] != 1:
    sys.exit("ABORT: Tracebit absent du store du service (funding_checks) -- rien lancé")
docs = glob.glob(os.path.join(cache, "docs", "*-5cce772a.json"))
if len(docs) != 1:
    sys.exit(f"ABORT: doc en cache introuvable ou ambigu : {docs}")
doc = json.load(open(docs[0]))
from funding.fetch import refetch_links
print(f"doc {os.path.basename(docs[0])} : {sum(1 for a in doc['articles'] if a['text'])} article(s) lus, "
      f"{len(refetch_links(doc))} source(s) fiable(s) à retenter")

from funding import cli
argv = ["targeted", "--startup-id", SID, "--refetch", "--db", db, "--max-cost", MAX_COST]
argv += ["--dry-run"] if MODE == "dry" else ["--yes", "--publish"]
print("python -m funding.cli " + " ".join(argv), flush=True)
rc = cli.main(argv)
print(f"store après : {counts()} | code retour {rc}")
sys.exit(rc)
PY
