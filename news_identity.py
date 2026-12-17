"""Conservative article identity shared by RSS storage and readers (no I/O)."""
from datetime import datetime, timezone


def article_identity(item):
    """Same publisher, exact title and publication instant; missing fields never merge.

    URL aliases are not separate articles. Different publishers, titles or dates
    remain separate, even if they report the same company or funding event.
    """
    source = item.get("source_id") or item.get("source_name")
    title, published = item.get("title"), item.get("published_at")
    if not source or not title or not published:
        return None
    try:
        published = datetime.fromisoformat(str(published).replace("Z", "+00:00"))
        if published.tzinfo is None:
            return None
        published = published.astimezone(timezone.utc).isoformat()
    except ValueError:
        return None
    return source, title, published
