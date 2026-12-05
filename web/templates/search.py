"""The home page (search, ingestion queue, news) and its owner-only nav link to /review."""
from web.templates.brand import FAVICON_LINKS, LOGO_CSS, LOGO_LINK
from web.templates.theme import (FONT_FACE_CSS, FONT_PRELOADS, JS_ACCENT, JS_INFO, JS_SUCCESS, JS_TEXT_MUTED, SECTOR_COLORS_JS,
                                 SECTOR_TEXT_CLOSE, SECTOR_TEXT_OPEN, THEME_CSS)
from web.templates.search_match import ESCAPE_HTML_JS, SEARCH_MATCH_JS
from web.templates.tour import HOME_TOUR_JS, TOUR_CSS, TOUR_JS


SEARCH_HTML = f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Kinn</title>
{FAVICON_LINKS}{FONT_PRELOADS}
  <style>
{THEME_CSS}{FONT_FACE_CSS}    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      background: var(--bg); color: var(--text);
      font-family: "Inter", var(--font-body);
      min-height: 100vh; display: flex; flex-direction: column;
      align-items: center; justify-content: flex-start;
      /* side gutter grows with the screen (Julien, 2026-10-23: the home used the full width of a laptop/desktop) */
      padding: 40px clamp(20px, 3vw, 56px) 40px;
    }}
    h1 {{ font-family: var(--font-display); font-size: 1.7rem; font-weight: 700; letter-spacing: -0.02em; color: var(--text); }}
{LOGO_CSS}    /* The title is the Kinn logo (2026-10-10), sized like the old text title; a link home like on every page. */
    #home-title {{ --logo-h: 30px; --logo-shift: -8px; line-height: 0; }}
    .subtitle {{ color: var(--text-muted); font-size: 0.95rem; margin-bottom: 48px; }}
    /* "Bandeau" layout (Julien, 2026-10-09): the header spans the content width, the search sits centred under it
       with the startup counter, and the news run as a horizontal strip below. Top-aligned rather than centred
       vertically: the results and the strip grow downwards without moving the search bar. The right edge stays
       free for the queue drawer. */
    #header-row {{
      width: 100%; max-width: 1680px; display: flex; align-items: center;   /* was 980px (2026-10-23) */
      gap: 12px; margin-bottom: 72px;   /* search + news lowered (Julien, 2026-10-10; was 28px) */
    }}
    #page {{ width: 100%; max-width: 1680px; display: flex; flex-direction: column; gap: 32px; min-width: 0; }}
    #center-col {{ width: 100%; max-width: 720px; margin: 0 auto; display: flex; flex-direction: column; min-width: 0; }}
    /* desktop: the strip sits a bit lower under the search (Julien, 2026-10-10); reset on mobile below */
    #news-section {{ width: 100%; min-width: 0; margin-top: 40px; }}
    #nav-actions {{ display: flex; align-items: center; gap: 14px; margin-left: auto; }}
    #nav-divider {{ width: 1px; height: 14px; background: var(--border); }}
    #nav-icons {{ display: flex; align-items: center; gap: 2px; }}
    .nav-icon-btn {{
      position: relative;
      display: flex; align-items: center; justify-content: center; flex-shrink: 0;
      width: 30px; height: 30px; border: 1px solid transparent; border-radius: 8px;
      color: var(--text-muted); transition: color 0.15s, border-color 0.15s, background 0.15s;
    }}
    .nav-icon-btn:hover {{ color: var(--text); background: var(--surface); border-color: var(--border); }}
    button.nav-icon-btn {{ background: none; cursor: pointer; padding: 0; }}
    /* A labelled button since the bandeau layout (2026-10-09): "En attente · N", N = what is queued or being
       processed in the user's scope (summary.active_count), hidden at 0. The error / unseen dots stay on its corner. */
    #queue-toggle-btn {{
      position: relative; display: inline-flex; align-items: center; gap: 6px; flex-shrink: 0;
      height: 30px; padding: 0 10px; background: var(--surface); border: 1px solid var(--border-strong); border-radius: 8px;
      color: var(--text-2); font: inherit; font-size: 12.5px; white-space: nowrap; cursor: pointer;
      transition: color 0.15s, border-color 0.15s, background 0.15s;
    }}
    #queue-toggle-btn svg {{ color: var(--text-muted); flex-shrink: 0; }}
    #queue-toggle-btn:hover {{ color: var(--text); border-color: var(--accent); }}
    #queue-toggle-btn.open {{ color: var(--text); border-color: var(--accent); background: var(--surface-2); }}
    #queue-count {{ font-weight: 600; }}
    .queue-dots {{ position: absolute; top: -3px; right: -3px; display: flex; gap: 2px; }}
    .queue-dot {{
      min-width: 14px; height: 14px; padding: 0 3px; border-radius: 999px;
      font-size: 9px; font-weight: 700; color: var(--surface); line-height: 14px;
      display: none;
    }}
    .queue-dot.show {{ display: block; }}
    .queue-dot.dot-error {{ background: var(--danger); }}
    .queue-dot.dot-unseen {{ background: var(--info); }}
    #review-badge {{
      position: absolute; top: -3px; right: -3px; min-width: 14px; height: 14px; padding: 0 3px;
      border-radius: 999px; background: var(--accent); color: var(--surface);
      font-size: 9px; font-weight: 700; line-height: 14px; text-align: center; display: none;
    }}
    #review-badge.show {{ display: block; }}
    #search-wrap {{ width: 100%; display: flex; gap: 10px; }}
    #search {{
      flex: 1; min-width: 0; padding: 16px 20px; font-size: 16px;
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
      color: var(--text); outline: none; transition: border-color 0.15s, box-shadow 0.15s;
    }}
    #search::placeholder {{ color: var(--text-muted); }}
    #search:focus {{ border-color: var(--accent); box-shadow: 0 0 0 3px rgba(var(--accent-rgb), 0.15); }}
    #add-btn {{
      display: none; flex-shrink: 0; padding: 0 22px; font-size: 15px; font-weight: 600;
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
      color: var(--text); cursor: pointer; transition: border-color 0.15s, background 0.15s, opacity 0.15s;
    }}
    #add-btn:hover {{ border-color: var(--accent); background: var(--surface-2); }}
    #add-btn:disabled {{ cursor: default; opacity: 0.6; }}
    .error {{ color: var(--danger); font-size: 14px; text-align: center; padding: 24px 0; }}
    #results {{ width: 100%; margin-top: 12px; display: flex; flex-direction: column; gap: 10px; }}
    .card {{
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
      padding: 16px; cursor: pointer; transition: border-color 0.15s, background 0.15s;
      display: flex; gap: 14px; align-items: flex-start;
    }}
    .card:hover, .card.active {{ border-color: var(--border-strong); background: var(--surface-2); }}
    /* matched part of the name (search highlight): bolder, no new colour */
    .card-name mark {{ background: transparent; color: inherit; font-weight: 700; }}
    /* native-script brand after the Latin name (compspro.name_native): discreet, same muted token as the description */
    .card-name .search-native {{ font-weight: 500; color: var(--text-muted); }}
    .card-logo {{
      width: 40px; height: 40px; border-radius: 50%; object-fit: contain; flex-shrink: 0;
      background: var(--text); padding: 6px;
    }}
    .card-logo-initial {{
      width: 40px; height: 40px; border-radius: 50%; flex-shrink: 0;
      display: flex; align-items: center; justify-content: center;
      font-family: var(--font-display); font-size: 15px; font-weight: 700;
    }}
    .card-body {{ flex: 1; min-width: 0; }}
    .card-name {{ font-family: var(--font-display); font-size: 16px; font-weight: 600; color: var(--text); margin-bottom: 8px; }}
    .badges {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }}
    .badge {{ font-size: 11px; padding: 3px 8px; border-radius: 5px; font-weight: 500; white-space: nowrap; }}
    .card-desc {{
      font-size: 13px; color: var(--text-muted); line-height: 1.5;
      display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
    }}
    .empty {{ color: var(--text-muted); font-size: 14px; text-align: center; padding: 24px 0; }}
    #logout-link {{
      display: flex; align-items: center; gap: 6px; color: var(--text-subtle); font-size: 13px;
      text-decoration: none; transition: color 0.15s; white-space: nowrap; flex-shrink: 0;
    }}
    #logout-link:hover {{ color: var(--text-faint); }}
    #logout-link svg {{ flex-shrink: 0; }}
    #queue-backdrop {{
      position: fixed; inset: 0; background: rgba(var(--shadow-rgb), 0.5);
      opacity: 0; pointer-events: none; transition: opacity 0.2s; z-index: 20;
    }}
    #queue-backdrop.open {{ opacity: 1; pointer-events: auto; }}
    #queue-drawer {{
      position: fixed; top: 0; right: 0; height: 100vh; width: 360px; max-width: 90vw;
      background: var(--bg); border-left: 1px solid var(--border);
      display: flex; flex-direction: column; padding: 20px;
      transform: translateX(100%); transition: transform 0.25s ease, box-shadow 0.25s ease; z-index: 21;
    }}
    /* the shadow only while open (2026-10-09): slid off-screen, the closed drawer still cast it 8-24px back onto
       the right edge of the page */
    #queue-drawer.open {{ transform: translateX(0); box-shadow: -8px 0 24px rgba(var(--shadow-rgb), 0.35); }}
    #queue-drawer-header {{
      display: flex; align-items: center; justify-content: space-between;
      margin-bottom: 20px; flex-shrink: 0;
    }}
    #queue-drawer-header span {{ font-family: var(--font-display); font-size: 15px; font-weight: 600; color: var(--text); }}
    #queue-close-btn {{
      background: none; border: none; color: var(--text-muted); font-size: 20px; line-height: 1;
      cursor: pointer; padding: 4px; transition: color 0.15s;
    }}
    #queue-close-btn:hover {{ color: var(--text); }}
    #queue-tabs {{ display: flex; gap: 8px; margin-bottom: 14px; flex-shrink: 0; }}
    .queue-tab {{
      display: flex; align-items: center; gap: 6px; padding: 6px 12px; font-size: 13px;
      font-weight: 600; color: var(--text-muted); background: var(--surface); border: 1px solid var(--border);
      border-radius: 20px; cursor: pointer; transition: color 0.15s, border-color 0.15s;
    }}
    .queue-tab:hover {{ color: var(--text); }}
    .queue-tab.active {{ color: var(--text); border-color: var(--border-active); }}
    .queue-tab-count {{
      font-size: 11px; font-weight: 700; color: var(--danger); background: rgba(var(--danger-rgb), 0.15);
      border-radius: 10px; padding: 1px 6px; display: none;
    }}
    .queue-tab-count.show {{ display: inline-block; }}
    #queue-scope-toggle {{ display: flex; gap: 8px; margin-bottom: 14px; flex-shrink: 0; }}
    .queue-scope-btn {{
      padding: 5px 10px; font-size: 12px; font-weight: 600; color: var(--text-muted); background: none;
      border: 1px solid var(--border); border-radius: 20px; cursor: pointer; transition: color 0.15s, border-color 0.15s;
    }}
    .queue-scope-btn:hover {{ color: var(--text); }}
    .queue-scope-btn.active {{ color: var(--text); border-color: var(--border-active); }}
    #queue-panel {{ display: flex; width: 100%; flex-direction: column; gap: 10px; overflow-y: auto; }}
    .queue-row {{
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
      padding: 14px 16px; display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px 12px;
    }}
    .queue-row-clickable {{ cursor: pointer; transition: border-color 0.15s, background 0.15s; }}
    .queue-row-clickable:hover {{ border-color: var(--border-strong); background: var(--surface-2); }}
    .queue-row-label {{ font-size: 14px; color: var(--text); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .queue-row-requester {{ font-size: 11px; color: var(--text-muted); display: block; margin-top: 2px; }}
    .queue-status {{
      display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end;
      gap: 8px; min-width: 0; max-width: 100%;
    }}
    .queue-badge {{ font-size: 12px; font-weight: 600; white-space: nowrap; display: flex; align-items: center; gap: 6px; flex-shrink: 0; max-width: 100%; }}
    .queue-badge.queued {{ color: var(--warning); }}
    .queue-badge.processing {{ color: var(--info); }}
    .queue-badge.done {{ color: var(--success); }}
    .queue-badge.error {{ color: var(--danger); display: block; white-space: normal; }}
    .queue-badge-msg {{
      min-width: 0; overflow: hidden; text-overflow: ellipsis;
      display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
      word-break: break-word; cursor: help;
    }}
    .retry-btn, .delete-btn {{
      flex-shrink: 0; padding: 4px 12px; font-size: 12px; font-weight: 600;
      background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
      color: var(--text); cursor: pointer; transition: border-color 0.15s, background 0.15s, opacity 0.15s;
    }}
    .retry-btn:hover {{ border-color: var(--accent); background: var(--surface-2); }}
    .retry-btn:disabled, .delete-btn:disabled {{ cursor: default; opacity: 0.6; }}
    .delete-btn {{ color: var(--danger); }}
    .delete-btn:hover {{ border-color: var(--danger); background: var(--danger-bg); }}
    .retry-error {{ color: var(--danger); font-size: 11px; flex-basis: 100%; }}
    .spinner {{
      width: 12px; height: 12px; border-radius: 50%;
      border: 2px solid var(--border); border-top-color: var(--info);
      animation: spin 0.7s linear infinite;
    }}
    @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
    /* Startup counter (2026-10-09): GET /api/stats/home, hidden when it fails. Sits next to the Kinn logo (the title)
       (Julien, 2026-10-09), set off by a thin divider, rather than under the search bar. */
    #home-stats {{
      display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; min-width: 0;
      padding-left: 12px; border-left: 1px solid var(--border); font-size: 13px; color: var(--text-muted);
    }}
    #home-stats[hidden], #home-stats-week[hidden] {{ display: none; }}
    #home-stats-total {{
      font-family: var(--font-display); font-size: 15px; font-weight: 700;
      letter-spacing: -0.01em; color: var(--text);
    }}
    #home-stats-week {{
      display: inline-flex; align-items: center; border-radius: 999px; padding: 2px 9px;
      background: var(--accent-a20); color: var(--accent-700); font-weight: 600; font-size: 12.5px;
    }}
    /* News du jour (2026-10-02): the day's articles from the curated media, restricted to funding rounds,
       commercial partnerships and acquisitions. A horizontal strip since 2026-10-09: compact cards in a row that
       scroll (and snap) sideways; the ‹ › buttons move it one card at a time, a finger swipes it. */
    #news-header {{ display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }}
    #news-header h2 {{
      font-family: var(--font-display); font-size: 0.95rem;
      font-weight: 600; letter-spacing: -0.01em; color: var(--text-muted);
    }}
    .news-header-sp {{ flex: 1; }}
    .news-arrows {{ display: flex; gap: 6px; }}
    .news-arrow {{
      width: 28px; height: 28px; border-radius: 50%; border: 1px solid var(--border-strong); background: var(--surface);
      color: var(--text-muted); font: inherit; font-size: 16px; line-height: 1; cursor: pointer;
      display: inline-flex; align-items: center; justify-content: center; padding: 0 0 2px;
      transition: color 0.15s, border-color 0.15s, opacity 0.15s;
    }}
    .news-arrow:hover:not(:disabled) {{ color: var(--text); border-color: var(--accent); }}
    .news-arrow:disabled {{ opacity: 0.4; cursor: default; }}
    #news-list {{
      display: flex; flex-direction: row; gap: 10px; min-height: 120px;
      overflow-x: auto; overflow-y: hidden; scroll-snap-type: x mandatory; overscroll-behavior-x: contain;
      padding-bottom: 8px; scrollbar-width: thin; scrollbar-color: var(--border) transparent;
    }}
    #news-list::-webkit-scrollbar {{ height: 6px; }}
    #news-list::-webkit-scrollbar-track {{ background: transparent; }}
    #news-list::-webkit-scrollbar-thumb {{ background: var(--border); border-radius: 3px; }}
    #news-list::-webkit-scrollbar-thumb:hover {{ background: var(--border-strong); }}
    #news-list > .empty, #news-list > .error {{ flex: 1 1 100%; align-self: center; }}
    .news-loading {{ flex: 1 1 100%; align-self: center; color: var(--text-faint); font-size: 13px; text-align: center; }}
    /* A fixed height: the excerpt only appears on hover (desktop), inside the room kept for it, so hovering a
       card never makes the strip jump. */
    .news-card {{
      flex: 0 0 230px; height: 184px; scroll-snap-align: start; overflow: hidden;
      background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 11px 13px;
      display: flex; flex-direction: column; gap: 6px;
      transition: border-color 0.15s, background 0.15s;
    }}
    .news-card:hover {{ border-color: var(--border-strong); }}
    /* One line, never two: the source name is the only part allowed to give way. */
    .news-meta {{ display: flex; align-items: center; flex-wrap: nowrap; gap: 7px; min-width: 0; }}
    .news-cat {{
      font-size: 9.5px; font-weight: 700;
      padding: 2px 6px; border-radius: 5px; white-space: nowrap; flex-shrink: 0;
    }}
    .news-source {{ font-size: 11.5px; font-weight: 500; color: var(--text-faint); min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .news-time {{ font-size: 11.5px; color: var(--text-subtle); white-space: nowrap; flex-shrink: 0; }}
    .news-hide-btn {{
      margin-left: auto; flex-shrink: 0; padding: 2px 5px; background: none; border: none;
      color: var(--icon-dim); font-size: 15px; line-height: 1; cursor: pointer; transition: color 0.15s;
    }}
    .news-hide-btn:hover {{ color: var(--danger); }}
    .news-title {{
      font-family: var(--font-display); font-size: 13.5px; font-weight: 600;
      color: var(--text); text-decoration: none; line-height: 1.35; flex-shrink: 0;
      display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden;
    }}
    .news-title:hover {{ color: var(--accent-700); }}
    .news-more-sources {{ font-size: 11px; color: var(--text-muted); line-height: 1.3;
      display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }}
    .news-more-source {{ color: var(--accent-700); text-decoration: underline; margin-left: 5px; }}
    .news-summary {{
      display: none; font-size: 12px; color: var(--text-muted); line-height: 1.45;
      -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
    }}
    @media (hover: hover) and (min-width: 641px) {{
      .news-card:hover .news-summary {{ display: -webkit-box; }}
    }}
    /* The linked startup: a pill at the bottom of the card, its initial on the first sector's colour. */
    .news-subject {{
      margin-top: auto; align-self: flex-start; max-width: 100%; flex-shrink: 0;
      display: inline-flex; align-items: center; gap: 6px; padding: 2px 10px 2px 3px;
      border: 1px solid var(--border-strong); background: var(--bg); border-radius: 999px;
      font-size: 12px; font-weight: 600; color: var(--text-2); text-decoration: none;
      transition: border-color 0.15s, color 0.15s;
    }}
    .news-subject:hover {{ border-color: var(--accent); color: var(--accent-700); }}
    .news-subject-initial {{
      width: 18px; height: 18px; border-radius: 50%; flex-shrink: 0;
      display: inline-flex; align-items: center; justify-content: center;
      font-family: var(--font-display); font-size: 10px; font-weight: 700;
      background: var(--surface-2); color: var(--text-muted);
    }}
    .news-subject-name {{ min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    /* Compact menu (2026-10-09, mobile; since 2026-10-23 below 1040px): the header's icons, the queue button, the edit switch and the logout
       link fold into one ☰ button whose badge sums the review and queue counts. */
    #menu-wrap {{ display: none; position: relative; margin-left: auto; }}
    #menu-btn {{
      position: relative; width: 38px; height: 38px; border-radius: 9px; cursor: pointer;
      border: 1px solid var(--border-strong); background: var(--surface); color: var(--text-2);
      display: inline-flex; align-items: center; justify-content: center; padding: 0;
    }}
    #menu-btn[aria-expanded="true"] {{ border-color: var(--accent); }}
    #menu-badge {{
      position: absolute; top: -4px; right: -4px; min-width: 15px; height: 15px; padding: 0 4px;
      border-radius: 999px; background: var(--accent); color: var(--surface);
      font-size: 9.5px; font-weight: 700; line-height: 15px; text-align: center; display: none;
    }}
    #menu-badge.show {{ display: block; }}
    #nav-menu {{
      display: none; position: absolute; top: calc(100% + 8px); right: 0; width: 248px; z-index: 15;
      background: var(--surface); border: 1px solid var(--border-strong); border-radius: 12px; padding: 6px;
      box-shadow: 0 10px 30px rgba(var(--shadow-rgb), 0.18);
    }}
    #nav-menu.open {{ display: block; }}
    #nav-menu hr {{ border: none; border-top: 1px solid var(--border); margin: 4px 2px; }}
    .nav-menu-item {{
      display: flex; align-items: center; gap: 10px; width: 100%; padding: 10px; border-radius: 8px;
      background: none; border: none; font: inherit; font-size: 14px; color: var(--text-2);
      text-decoration: none; text-align: left; cursor: pointer;
    }}
    .nav-menu-item:hover, .nav-menu-item:focus-visible {{ background: var(--surface-2); color: var(--text); outline: none; }}
    .nav-menu-item svg {{ color: var(--text-muted); flex-shrink: 0; }}
    .nav-menu-count {{
      margin-left: auto; min-width: 18px; padding: 0 6px; border-radius: 8px; text-align: center;
      background: var(--accent); color: var(--surface); font-size: 10.5px; font-weight: 700; line-height: 17px; display: none;
    }}
    .nav-menu-count.show {{ display: inline-block; }}
    .nav-menu-dots {{ display: inline-flex; gap: 3px; margin-left: auto; }}
    .nav-menu-dots + .nav-menu-count {{ margin-left: 6px; }}
    .nav-menu-sw {{
      position: relative; margin-left: auto; width: 34px; height: 19px; flex-shrink: 0; border-radius: 10px;
      background: var(--surface-2); border: 1px solid var(--border-strong);
    }}
    .nav-menu-sw::after {{
      content: ""; position: absolute; top: 2px; left: 2px; width: 13px; height: 13px; border-radius: 50%;
      background: var(--text-faint);
    }}
    .nav-menu-item[aria-checked="true"] .nav-menu-sw {{ background: var(--accent); border-color: var(--accent); }}
    .nav-menu-item[aria-checked="true"] .nav-menu-sw::after {{ left: 17px; background: var(--surface); }}
    /* The header's controls need ~1000px: below that they fold into the ☰ menu instead of crushing the counter
       (2026-10-23; was 640px). Keep in sync with tourNarrow() in web/templates/tour.py. */
    #home-stats > span {{ white-space: nowrap; }}
    @media (max-width: 1040px) {{
      #nav-actions {{ display: none; }}
      #menu-wrap {{ display: block; }}
    }}
    @media (max-width: 640px) {{
      body {{ padding: 18px 16px 32px; }}
      h1 {{ font-size: 1.4rem; }}
      #home-title {{ --logo-h: 26px; }}
      #header-row {{ margin-bottom: 32px; }}
      #page {{ gap: 26px; }}
      #news-section {{ margin-top: 0; }}
      #home-stats {{ font-size: 12px; padding-left: 10px; }}
      #home-stats-total {{ font-size: 13.5px; }}
      .news-card {{ flex-basis: 78%; height: 144px; }}
    }}
    @media (max-width: 480px) {{
      .subtitle {{ margin-bottom: 32px; }}
      #search-wrap {{ flex-wrap: wrap; }}
      #add-btn {{ flex: 1 1 100%; padding: 12px; }}
      .card {{ padding: 14px; gap: 10px; }}
      #queue-drawer {{ width: 100%; max-width: 100vw; padding: 16px; }}
    }}
{TOUR_CSS}
  </style>
</head>
<body>
  <div id="header-row">
    <h1 id="home-title">{LOGO_LINK}</h1>
    <div id="home-stats" hidden>
      <span><b id="home-stats-total"></b> startups en base</span>
      <span id="home-stats-week" hidden></span>
    </div>
    <div id="nav-actions">
      <div id="nav-icons">
      __GRAPH_NAV_LINK__
      <button id="tour-btn" class="nav-icon-btn" type="button" aria-label="Tutoriel" title="Revoir le tutoriel">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <circle cx="12" cy="12" r="9"/><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 2.5-3 4.5"/><path d="M12 17.5h.01"/>
        </svg>
      </button>
      </div>
      <button id="queue-toggle-btn" type="button" title="Ouvrir la liste d’attente">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none">
          <circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2"/>
          <path d="M12 7v5l3.5 2" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
        <span>En attente</span><span id="queue-count"></span>
        <span class="queue-dots">
          <span id="queue-dot-error" class="queue-dot dot-error"></span>
          <span id="queue-dot-unseen" class="queue-dot dot-unseen"></span>
        </span>
      </button>
__EDIT_TOGGLE__      <div id="nav-divider"></div>
      <a href="#" id="logout-link" aria-label="Déconnexion" title="Déconnexion" onclick="smapLogout(); return false;">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none">
          <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
          <path d="M16 17l5-5-5-5" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
          <path d="M21 12H9" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
        <span>Déconnexion</span>
      </a>
    </div>
    <div id="menu-wrap">
      <button id="menu-btn" type="button" aria-label="Menu" aria-haspopup="true" aria-expanded="false" aria-controls="nav-menu">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 7h16M4 12h16M4 17h16"/></svg>
        <span id="menu-badge" aria-hidden="true"></span>
      </button>
      <div id="nav-menu" role="menu" aria-label="Menu">
__NAV_MENU__
      </div>
    </div>
  </div>
  <div id="page">
    <div id="center-col">
      <div id="search-wrap">
        <input id="search" type="text" placeholder="Rechercher une startup…" autocomplete="off">
        <button id="add-btn" type="button">Ajouter</button>
      </div>
      <div id="results"></div>
    </div>
    <!-- Only three event types, by design (2026-10-02): levées, partenariats
         commerciaux, acquisitions. Anything else a feed carries is stored as
         'other' by news.py and is not reachable from /api/news. -->
__NEWS_SECTION__
  </div>
  <div id="queue-backdrop"></div>
  <div id="queue-drawer">
    <div id="queue-drawer-header">
      <span>En attente</span>
      <button id="queue-close-btn" type="button" aria-label="Fermer">×</button>
    </div>
    <div id="queue-tabs">
      <button class="queue-tab active" data-status="" type="button">Tous</button>
      <button class="queue-tab" data-status="error" type="button">Échecs<span id="queue-tab-error-count" class="queue-tab-count"></span></button>
    </div>
    __QUEUE_SCOPE_TOGGLE__
    <div id="queue-panel"></div>
  </div>

  <script>
{SECTOR_COLORS_JS}
{SEARCH_MATCH_JS}

const searchEl  = document.getElementById("search");
const resultsEl = document.getElementById("results");
const addBtn    = document.getElementById("add-btn");
let timer;
let lastQuery = "";
// Stale-response guard: each search gets a token, and the previous request is aborted; only the latest one renders.
let searchSeq = 0;
let searchAbort = null;

searchEl.addEventListener("input", () => {{
  clearTimeout(timer);
  timer = setTimeout(() => doSearch(searchEl.value.trim()), 300);
}});

resultsEl.addEventListener("click", e => {{
  const card = e.target.closest(".card");
  if (card) go(card.dataset.kind || "startup", card.dataset.domain, card.dataset.slug);
}});

// Keyboard: ↑/↓ move over the cards, Enter opens one, Escape clears the list; "/" focuses the search.
const searchNav = searchKeyNav(searchEl, resultsEl, ".card",
  card => go(card.dataset.kind || "startup", card.dataset.domain, card.dataset.slug),
  () => {{ resultsEl.innerHTML = ""; addBtn.style.display = "none"; }});
searchSlashShortcut(searchEl);

// The "Ajouter" button posts lastQuery straight to /api/ingest as a URL --
// only makes sense to show it when the query actually looks like one, since a
// plain startup name (no dot, has spaces) would just fail the ingest call.
function looksLikeUrl(q) {{
  return /^https?:\\/\\//i.test(q) || /^[a-z0-9-]+(\\.[a-z0-9-]+)+(\\/\\S*)?$/i.test(q);
}}

function doSearch(q) {{
  lastQuery = q;
  const seq = ++searchSeq;
  if (searchAbort) {{ searchAbort.abort(); searchAbort = null; }}
  if (q.length < 2) {{ resultsEl.innerHTML = ""; addBtn.style.display = "none"; searchNav.reset(); return; }}
  const ctrl = typeof AbortController === "function" ? new AbortController() : null;
  searchAbort = ctrl;
  fetch("/api/search?q=" + encodeURIComponent(q), ctrl ? {{ signal: ctrl.signal }} : {{}})
    .then(r => {{
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }})
    .then(data => {{
      if (seq !== searchSeq) return;   // an older response arriving late: the newer query owns the list
      render(Array.isArray(data) ? data : []);
    }})
    .catch(err => {{
      // Aborted, network or server error: quiet -- no stale list, no uncaught rejection.
      if (seq !== searchSeq || (err && err.name === "AbortError")) return;
      resultsEl.innerHTML = "";
      addBtn.style.display = "none";
      searchNav.reset();
    }});
}}

function render(data) {{
  searchNav.reset();
  const q = lastQuery;
  if (!data.length) {{
    if (looksLikeUrl(lastQuery)) {{
      resultsEl.innerHTML = '<div class="empty">Aucune startup trouvée</div>';
      addBtn.style.display = "inline-block";
    }} else {{
      resultsEl.innerHTML = '<div class="empty">Aucune startup trouvée. Entrez l’URL du site de la startup pour l’ajouter.</div>';
      addBtn.style.display = "none";
    }}
    return;
  }}
  addBtn.style.display = "none";
  resultsEl.innerHTML = data.map(s => {{
    if (s.kind === "investor") {{
      const initial = escapeHtml((s.name || "?")[0].toUpperCase());
      return `<div class="card" data-kind="investor" data-slug="${{escapeHtml(s.slug)}}">
        ${{s.favicon_url
          ? `<img class="card-logo" src="${{escapeHtml(s.favicon_url)}}" style="background:${{escapeHtml(faviconBg(s))}}" alt="" onerror="handleLogoImgError(this)" data-fallback-class="card-logo-initial" data-fallback-bg="var(--investor-100)" data-fallback-color="var(--investor-700)" data-fallback-initial="${{initial}}">`
          : `<div class="card-logo-initial" style="background:var(--investor-100); color:var(--investor-700)">${{initial}}</div>`}}
        <div class="card-body">
          <div class="card-name">${{searchHighlight(s.name, q)}}</div>
          <div class="badges"><span class="badge" style="background:var(--investor-100); color:var(--investor-700)">Investisseur</span></div>
        </div>
      </div>`;
    }}
    const badges = (s.sectors || []).map(sec => {{
      const c = SECTOR_COLORS[sec] || DEFAULT_COLOR;
      return `<span class="badge" style="background:${{c}}26; color:{SECTOR_TEXT_OPEN}${{c}}{SECTOR_TEXT_CLOSE}">${{escapeHtml(sec)}}</span>`;
    }}).join("") + aiBadge(s.tags);
    const color   = sectorColor(s.sectors);
    const initial = escapeHtml((s.name || "?")[0].toUpperCase());
    const logoHtml = s.flaticon_url
      ? `<img class="card-logo" src="${{escapeHtml(s.flaticon_url)}}" style="background:${{escapeHtml(faviconBg(s))}}" alt="" onerror="handleLogoImgError(this)" data-fallback-class="card-logo-initial" data-fallback-bg="${{color}}26" data-fallback-color="{SECTOR_TEXT_OPEN}${{color}}{SECTOR_TEXT_CLOSE}" data-fallback-initial="${{initial}}">`
      : `<div class="card-logo-initial" style="background:${{color}}26; color:{SECTOR_TEXT_OPEN}${{color}}{SECTOR_TEXT_CLOSE}">${{initial}}</div>`;
    return `<div class="card" data-kind="startup" data-domain="${{escapeHtml(s.domain)}}">
      ${{logoHtml}}
      <div class="card-body">
        <div class="card-name">${{searchHighlight(s.name, q)}}${{searchNativeHtml(s.name_native, q)}}${{searchFormerHtml(s.former_names, q)}}</div>
        <div class="badges">${{badges}}</div>
        <div class="card-desc">${{escapeHtml(s.description || "")}}</div>
      </div>
    </div>`;
  }}).join("");
}}

function go(kind, domain, slug) {{
  window.location.href = kind === "investor"
    ? "/investor/" + encodeURIComponent(slug)
    : "/startup/" + encodeURIComponent(domain);
}}

const queuePanel     = document.getElementById("queue-panel");
const queueDrawer    = document.getElementById("queue-drawer");
const queueBackdrop  = document.getElementById("queue-backdrop");
const queueToggleBtn = document.getElementById("queue-toggle-btn");
const queueCloseBtn  = document.getElementById("queue-close-btn");
const queueTabs      = document.querySelectorAll(".queue-tab");
const queueScopeBtns = document.querySelectorAll(".queue-scope-btn");
let queuePollTimer;
let queueStatusFilter = "";  // "" = Tous, "error" = Échecs tab
// Owner-only ("all" vs "mine") -- absent for a non-owner, whose view is
// always restricted to their own rows server-side regardless of this value.
let queueScope = "all";

queueTabs.forEach(tab => tab.addEventListener("click", () => {{
  queueStatusFilter = tab.dataset.status;
  queueTabs.forEach(t => t.classList.toggle("active", t === tab));
  pollQueue();
}}));

queueScopeBtns.forEach(btn => btn.addEventListener("click", () => {{
  queueScope = btn.dataset.scope;
  queueScopeBtns.forEach(b => b.classList.toggle("active", b === btn));
  pollQueue();
  pollSummary();
}}));

function openQueueDrawer() {{
  queueDrawer.classList.add("open");
  queueBackdrop.classList.add("open");
  queueToggleBtn.classList.add("open");
  pollQueue();
  if (queuePollTimer) clearInterval(queuePollTimer);
  queuePollTimer = setInterval(pollQueue, 2000);
  fetch("/api/ingestion-queue/mark-seen", {{ method: "POST" }})
    .then(() => pollSummary())
    .catch(() => {{}});
}}

function closeQueueDrawer() {{
  queueDrawer.classList.remove("open");
  queueBackdrop.classList.remove("open");
  queueToggleBtn.classList.remove("open");
  if (queuePollTimer) clearInterval(queuePollTimer);
}}

queueToggleBtn.addEventListener("click", openQueueDrawer);
queueCloseBtn.addEventListener("click", closeQueueDrawer);
queueBackdrop.addEventListener("click", closeQueueDrawer);

function pollQueue() {{
  const params = new URLSearchParams();
  if (queueStatusFilter) params.set("status", queueStatusFilter);
  if (queueScopeBtns.length) params.set("scope", queueScope);
  const qs = params.toString() ? "?" + params.toString() : "";
  fetch("/api/ingestion-queue" + qs)
    .then(r => r.json())
    .then(rows => {{
      renderQueue(rows);
    }})
    .catch(err => {{
      queuePanel.innerHTML = `<div class="error">${{err.message}}</div>`;
    }});
}}

const queueDotError      = document.getElementById("queue-dot-error");
const queueDotUnseen     = document.getElementById("queue-dot-unseen");
const queueTabErrorCount = document.getElementById("queue-tab-error-count");
const queueCountEl       = document.getElementById("queue-count");
const menuQueueCountEl   = document.getElementById("nm-queue-count");
const menuBadgeEl        = document.getElementById("menu-badge");
// The ☰ badge sums what the header's own badges show: rows waiting on /review (owner) + ingestions in flight.
const headerCounts = {{ review: 0, queue: 0 }};

function paintMenuBadge() {{
  const n = headerCounts.review + headerCounts.queue;
  menuBadgeEl.textContent = n > 99 ? "99+" : n;
  menuBadgeEl.classList.toggle("show", n > 0);
}}

function setQueueActive(n) {{
  headerCounts.queue = n || 0;
  queueCountEl.textContent = n > 0 ? ` · ${{n}}` : "";
  if (menuQueueCountEl) {{
    menuQueueCountEl.textContent = n > 0 ? n : "";
    menuQueueCountEl.classList.toggle("show", n > 0);
  }}
  paintMenuBadge();
}}

function pollSummary() {{
  const qs = queueScopeBtns.length ? "?scope=" + encodeURIComponent(queueScope) : "";
  fetch("/api/ingestion-queue/summary" + qs)
    .then(r => r.json())
    .then(data => {{
      queueDotError.textContent = data.error_count;
      queueDotError.classList.toggle("show", data.error_count > 0);
      queueDotUnseen.textContent = data.unseen_done_count;
      queueDotUnseen.classList.toggle("show", data.unseen_done_count > 0);
      queueTabErrorCount.textContent = data.error_count;
      queueTabErrorCount.classList.toggle("show", data.error_count > 0);
      setQueueActive(data.active_count || 0);
      const menuDotError = document.getElementById("nm-dot-error");
      const menuDotUnseen = document.getElementById("nm-dot-unseen");
      menuDotError.textContent = data.error_count;
      menuDotError.classList.toggle("show", data.error_count > 0);
      menuDotUnseen.textContent = data.unseen_done_count;
      menuDotUnseen.classList.toggle("show", data.unseen_done_count > 0);
    }})
    .catch(() => {{ /* transient failure -- leave badges at their last-known values */ }});
}}

pollSummary();
// 15s, not 5s (2026-10-05): this runs for as long as the tab is open, whether or not the
// drawer is. It only feeds two notification dots, and three times fewer requests leaves the
// connection to the search the user just typed. The drawer itself still polls every 2s
// while it is open, which is where a live status actually matters.
setInterval(pollSummary, 15000);
document.addEventListener("visibilitychange", () => {{
  if (!document.hidden) pollSummary();
}});

{ESCAPE_HTML_JS}

// Shared onerror fallback for every <img> pointing at a flaticon_url/logo_url
// -- a missing file (StaticFiles 404) or an unreadable one otherwise shows
// the browser's native broken-image glyph, in cards and in the graph alike.
// Reads its replacement's styling off data-fallback-* attributes (set by
// each caller) and builds it via DOM APIs, not string concatenation --
// textContent is used for the initial, so this is safe regardless of what
// characters a startup's name happens to start with.
function handleLogoImgError(imgEl) {{
  const div = document.createElement("div");
  div.className = imgEl.dataset.fallbackClass;
  if (imgEl.dataset.fallbackBg) div.style.background = imgEl.dataset.fallbackBg;
  if (imgEl.dataset.fallbackColor) div.style.color = imgEl.dataset.fallbackColor;
  div.textContent = imgEl.dataset.fallbackInitial || "";
  imgEl.replaceWith(div);
}}

// Error messages can be arbitrarily long (raw API error bodies) -- clamp what's
// shown inline so a single row can't blow out the card's width; the full text
// is still reachable via the title tooltip set alongside this in QUEUE_BADGES.error.
function truncate(str, n) {{
  return str.length > n ? str.slice(0, n - 1) + "…" : str;
}}

const QUEUE_BADGES = {{
  queued:     () => `<span class="queue-badge queued">🟡 Demande reçue</span>`,
  processing: () => `<span class="queue-badge processing"><span class="spinner"></span> Traitement en cours…</span>`,
  done:       row => {{
    const result = row.result || {{}};
    const label = result.action === "already_exists" ? "Fiche déjà existante" : "Fiche disponible";
    return `<span class="queue-badge done">✅ ${{label}}${{result.name ? ` — ${{escapeHtml(result.name)}}` : ""}}</span>`;
  }},
  error:      row => {{
    const msg = row.error_message || "";
    return `<span class="queue-badge error"><span class="queue-badge-msg" title="${{escapeHtml(msg)}}">🔴 Échec — ${{escapeHtml(truncate(msg, 160))}}</span></span>`
      + `<button class="retry-btn" data-id="${{row.id}}">Relancer</button>`
      + `<button class="delete-btn" data-id="${{row.id}}">Supprimer</button>`;
  }},
}};

function renderQueue(data) {{
  if (!data.length) {{
    queuePanel.innerHTML = queueStatusFilter === "error"
      ? '<div class="empty">Aucun échec.</div>'
      : '<div class="empty">Aucun élément en file d’attente.</div>';
    return;
  }}
  queuePanel.innerHTML = data.map(row => {{
    const label = row.status === "done" ? ((row.result || {{}}).name || row.url) : row.url;
    const badge = (QUEUE_BADGES[row.status] || QUEUE_BADGES.error)(row);
    // requester_email is only ever present in the owner's response (see
    // api_ingestion_queue) -- a non-owner's rows are always their own, so
    // there's nothing useful to label there.
    // requester_label: the email, or "Agent Kinn" for a row the agent queued itself.
    const requester = row.requester_label
      ? `<span class="queue-row-requester">${{escapeHtml(row.requester_label)}}</span>`
      : (("requester_email" in row) ? `<span class="queue-row-requester">(non attribué)</span>` : "");
    // Clickable only once the startup actually exists to navigate to --
    // domain is only present on the result of a successful ("done") ingest
    // (main.py's _ingest_sync return value), never on queued/processing/error
    // rows. A row from before "domain" was added to that dict (see
    // pipeline-scope-tradeoff memory) just stays non-clickable, same as today.
    const domain = row.status === "done" ? (row.result || {{}}).domain : null;
    const clickableClass = domain ? " queue-row-clickable" : "";
    const domainAttr = domain ? ` data-domain="${{escapeHtml(domain)}}"` : "";
    return `<div class="queue-row${{clickableClass}}"${{domainAttr}}>
      <div class="queue-row-label">${{escapeHtml(label)}}${{requester}}</div>
      <div class="queue-status">${{badge}}</div>
    </div>`;
  }}).join("");
}}

queuePanel.addEventListener("click", e => {{
  const retryBtn = e.target.closest(".retry-btn");
  if (retryBtn) {{
    const id = retryBtn.dataset.id;
    retryBtn.disabled = true;
    retryBtn.textContent = "Relance…";
    fetch(`/api/ingestion-queue/${{id}}/retry`, {{ method: "POST" }})
      .then(async r => {{
        const body = await r.json();
        if (!r.ok) throw new Error(body.detail || "Erreur inconnue");
        return body;
      }})
      .then(() => pollQueue())
      .catch(err => {{
        retryBtn.disabled = false;
        retryBtn.textContent = "Relancer";
        retryBtn.insertAdjacentHTML("afterend", `<span class="retry-error">${{escapeHtml(err.message)}}</span>`);
      }});
    return;
  }}

  const deleteBtn = e.target.closest(".delete-btn");
  if (deleteBtn) {{
    const id = deleteBtn.dataset.id;
    deleteBtn.disabled = true;
    deleteBtn.textContent = "Suppression…";
    fetch(`/api/ingestion-queue/${{id}}`, {{ method: "DELETE" }})
      .then(async r => {{
        if (!r.ok) {{
          const body = await r.json().catch(() => ({{}}));
          throw new Error(body.detail || "Erreur inconnue");
        }}
      }})
      .then(() => {{ pollQueue(); pollSummary(); }})
      .catch(err => {{
        deleteBtn.disabled = false;
        deleteBtn.textContent = "Supprimer";
        deleteBtn.insertAdjacentHTML("afterend", `<span class="retry-error">${{escapeHtml(err.message)}}</span>`);
      }});
    return;
  }}

  const row = e.target.closest(".queue-row-clickable");
  if (row) {{
    window.location.href = "/startup/" + encodeURIComponent(row.dataset.domain);
  }}
}});

addBtn.addEventListener("click", () => {{
  const url = lastQuery;
  if (!url) return;
  addBtn.disabled = true;
  addBtn.textContent = "Ajout en cours…";
  fetch("/api/ingest?url=" + encodeURIComponent(url), {{ method: "POST" }})
    .then(async r => {{
      const body = await r.json();
      if (!r.ok) throw new Error(body.detail || "Erreur inconnue");
      return body;
    }})
    .then(() => {{
      // Enqueued for background processing (Epic 6, Story 6.1). The item's
      // live status badge is shown in the "En attente" drawer (Story 6.2) --
      // stay on the search view instead of jumping there automatically.
      addBtn.disabled = false;
      addBtn.textContent = "Ajouter";
      addBtn.style.display = "none";
      searchEl.value = "";
      lastQuery = "";
      resultsEl.innerHTML = '<div class="empty">Demande reçue — suivez son traitement dans « En attente ».</div>';
      pollSummary();
    }})
    .catch(err => {{
      addBtn.disabled = false;
      addBtn.textContent = "Ajouter";
      resultsEl.innerHTML = `<div class="error">${{escapeHtml(err.message)}}</div>`;
    }});
}});

// ---- News du jour ---------------------------------------------------------
// Served from the DB by /api/news; the feeds themselves are polled by
// graph_app's _news_refresher (or `python news.py --refresh`), never from here.
// Every member has #news-section since 2026-10-10; the pieces below still
// check for it first (a page without it must not break the script).
const newsListEl  = document.getElementById("news-list");
const newsPrevBtn = document.getElementById("news-prev");
const newsNextBtn = document.getElementById("news-next");

// One fixed window, no controls (2026-10-03): the section answers "what
// happened lately", and with ~20 articles a week there is nothing to filter.
const NEWS_DAYS = 7;

const NEWS_CATEGORIES = {{
  funding:     {{ label: "Levée",       color: "{JS_SUCCESS}" }},
  partnership: {{ label: "Partenariat", color: "{JS_INFO}" }},
  acquisition: {{ label: "Acquisition", color: "{JS_ACCENT}" }},
}};

let newsCanHide = false;

function newsDateLabel(iso) {{
  const d = new Date(iso);
  if (isNaN(d)) return "";
  // Today's articles get the hour (it tells you how fresh they are); older ones
  // get the date alone -- the exact minute of a five-day-old round is noise.
  const today = new Date();
  const sameDay = d.getDate() === today.getDate() && d.getMonth() === today.getMonth()
    && d.getFullYear() === today.getFullYear();
  return sameDay
    ? d.toLocaleTimeString("fr-FR", {{ hour: "2-digit", minute: "2-digit" }})
    : d.toLocaleDateString("fr-FR", {{ day: "numeric", month: "short" }});
}}

// The startup the matcher linked (migration 028), as a pill at the bottom of the card: its initial on its first
// sector's colour (the same tint + text pair as the search results' initials), a neutral disc when it has none.
// The page is keyed on the domain, so an item whose company has no domain carries no pill rather than a dead link.
function newsSubjectPill(startup) {{
  if (!startup || !startup.domain) return "";
  const name = startup.name || startup.domain;
  const initial = escapeHtml(name[0].toUpperCase());
  const sectors = startup.sectors || [];
  const c = sectors.length ? sectorColor(sectors) : null;
  const disc = c
    ? `<span class="news-subject-initial" style="background:${{c}}26; color:{SECTOR_TEXT_OPEN}${{c}}{SECTOR_TEXT_CLOSE}">${{initial}}</span>`
    : `<span class="news-subject-initial">${{initial}}</span>`;
  return `<a class="news-subject" href="/startup/${{encodeURIComponent(startup.domain)}}" title="Voir la page de ${{escapeHtml(name)}}">`
    + `${{disc}}<span class="news-subject-name">${{escapeHtml(name)}}</span></a>`;
}}

function renderNews(data) {{
  newsCanHide = !!data.can_hide;
  const keepScroll = newsListEl.scrollLeft;

  if (!data.items.length) {{
    newsListEl.innerHTML = '<div class="empty">Aucune levée, partenariat ou acquisition ces derniers jours.</div>';
    updateNewsArrows();
    return;
  }}

  newsListEl.innerHTML = data.items.map(item => {{
    const cat = NEWS_CATEGORIES[item.category] || {{ label: item.category, color: "{JS_TEXT_MUTED}" }};
    const hideBtn = newsCanHide
      ? `<button class="news-hide-btn" data-id="${{item.id}}" type="button" title="Masquer — faux positif du filtre" aria-label="Masquer">×</button>`
      : "";
    const summary = item.summary ? `<div class="news-summary">${{escapeHtml(item.summary)}}</div>` : "";
    const extraSources = (item.sources || []).length > 1
      ? `<div class="news-more-sources">Autres sources : ` + item.sources.slice(1).map(source =>
          `<a class="news-more-source" href="${{escapeHtml(source.url)}}" target="_blank" rel="noopener noreferrer" title="${{escapeHtml(source.title || "")}}">${{escapeHtml(source.source_name || "Article")}}</a>`
        ).join("") + `</div>` : "";
    // rel="noopener noreferrer": an article URL comes from a third-party feed,
    // so the opened tab must get no handle on this one.
    return `<div class="news-card">
      <div class="news-meta">
        <span class="news-cat" style="background:${{cat.color}}26; color:${{cat.color}}">${{escapeHtml(cat.label)}}</span>
        <span class="news-source">${{escapeHtml(item.source_name || "")}}</span>
        <span class="news-time">· ${{escapeHtml(newsDateLabel(item.published_at))}}</span>
        ${{hideBtn}}
      </div>
      <a class="news-title" href="${{escapeHtml(item.url)}}" target="_blank" rel="noopener noreferrer" title="${{escapeHtml(item.title)}}">${{escapeHtml(item.title)}}</a>
      ${{extraSources}}
      ${{summary}}
      ${{newsSubjectPill(item.startup)}}
    </div>`;
  }}).join("");
  // The two-minute refresh must not throw the reader back to the first card.
  newsListEl.scrollLeft = keepScroll;
  updateNewsArrows();
}}

function loadNews() {{
  fetch("/api/news?days=" + NEWS_DAYS)
    .then(r => r.ok ? r.json() : Promise.reject(new Error("Impossible de charger les news.")))
    .then(renderNews)
    .catch(err => {{
      newsListEl.innerHTML = `<div class="error">${{escapeHtml(err.message)}}</div>`;
      updateNewsArrows();
    }});
}}

// One card per click: the width of a card plus the gap, so scroll-snap lands on the next one.
function newsStep() {{
  const card = newsListEl.querySelector(".news-card");
  return card ? card.getBoundingClientRect().width + 10 : 240;
}}

function updateNewsArrows() {{
  if (!newsPrevBtn) return;
  const max = newsListEl.scrollWidth - newsListEl.clientWidth;
  newsPrevBtn.disabled = newsListEl.scrollLeft <= 2;
  newsNextBtn.disabled = newsListEl.scrollLeft >= max - 2;
}}

if (newsListEl) {{
  newsListEl.addEventListener("click", e => {{
    const btn = e.target.closest(".news-hide-btn");
    if (!btn) return;
    btn.disabled = true;
    fetch(`/api/news/${{btn.dataset.id}}/hide`, {{ method: "POST" }})
      .then(r => {{ if (!r.ok) throw new Error("Impossible de masquer cet article."); }})
      .then(() => loadNews())
      .catch(err => {{
        btn.disabled = false;
        btn.insertAdjacentHTML("afterend", `<span class="retry-error">${{escapeHtml(err.message)}}</span>`);
      }});
  }});
  newsPrevBtn.addEventListener("click", () => newsListEl.scrollBy({{ left: -newsStep(), behavior: "smooth" }}));
  newsNextBtn.addEventListener("click", () => newsListEl.scrollBy({{ left: newsStep(), behavior: "smooth" }}));
  newsListEl.addEventListener("scroll", updateNewsArrows, {{ passive: true }});
  window.addEventListener("resize", updateNewsArrows);
  loadNews();
  // Picked up without a reload when the refresher stores something new; the
  // section is static otherwise, so this stays far slower than the queue's poll.
  setInterval(loadNews, 120000);
}}

// ---- Startup counter --------------------------------------------------------
// "3 567 startups en base · +348 cette semaine" (2026-10-09), from /api/stats/home (cached 5 min server-side).
// French grouping with a narrow no-break space; any failure leaves the line hidden.
const homeStatsEl = document.getElementById("home-stats");

function frNumber(n) {{
  return String(Math.max(0, Math.round(n || 0))).replace(/\\B(?=(\\d{{3}})+(?!\\d))/g, "\\u202f");
}}

fetch("/api/stats/home")
  .then(r => r.ok ? r.json() : Promise.reject(new Error(r.status)))
  .then(d => {{
    if (typeof d.startups !== "number") return;
    document.getElementById("home-stats-total").textContent = frNumber(d.startups);
    const week = document.getElementById("home-stats-week");
    week.textContent = `+${{frNumber(d.added_7d)}} cette semaine`;
    week.hidden = !(d.added_7d > 0);
    homeStatsEl.hidden = false;
  }})
  .catch(() => {{ homeStatsEl.hidden = true; }});

// ---- Mobile menu ------------------------------------------------------------
const menuBtn = document.getElementById("menu-btn");
const navMenu = document.getElementById("nav-menu");

function setMenu(open) {{
  navMenu.classList.toggle("open", open);
  menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
}}

function smapLogout() {{
  fetch("/api/logout", {{ method: "POST" }}).then(() => location.href = "/login");
}}

menuBtn.addEventListener("click", e => {{
  e.stopPropagation();
  setMenu(!navMenu.classList.contains("open"));
}});
document.addEventListener("click", e => {{
  if (navMenu.classList.contains("open") && !e.target.closest("#menu-wrap")) setMenu(false);
}});
document.addEventListener("keydown", e => {{
  if (e.key === "Escape" && navMenu.classList.contains("open")) {{ setMenu(false); menuBtn.focus(); }}
}});
navMenu.addEventListener("click", e => {{
  const item = e.target.closest("[data-action]");
  if (!item) return;
  setMenu(false);
  if (item.dataset.action === "queue") openQueueDrawer();
  else if (item.dataset.action === "tour") startHomeTour();
  else if (item.dataset.action === "logout") smapLogout();
}});

// Badge on the /review icon: how many rows are still waiting there (2026-10-05). Owner-only like the icon
// itself, so no badge element means nothing to fetch. Refreshed on the news section's own slow cadence --
// the figure moves when an ingestion lands or the tracking runs, not by the second -- and silent on failure:
// an unreachable count is a missing badge, not an error on the home page.
const reviewBadgeEl = document.getElementById("review-badge");

function loadReviewCount() {{
  fetch("/api/review/count")
    .then(r => r.ok ? r.json() : Promise.reject(new Error(r.status)))
    .then(d => {{
      const n = d.total || 0;
      reviewBadgeEl.textContent = n > 99 ? "99+" : n;
      reviewBadgeEl.classList.toggle("show", n > 0);
      const menuCount = document.getElementById("nm-rv-count");
      if (menuCount) {{
        menuCount.textContent = n > 99 ? "99+" : n;
        menuCount.classList.toggle("show", n > 0);
      }}
      headerCounts.review = n;
      paintMenuBadge();
      reviewBadgeEl.closest("a").title = n
        ? `Revue manuelle : ${{n}} ligne(s) à traiter`
        : "Revue manuelle : ce qui manque à la carte";
    }})
    .catch(() => reviewBadgeEl.classList.remove("show"));
}}

if (reviewBadgeEl) {{
  loadReviewCount();
  setInterval(loadReviewCount, 120000);
}}

const SHOW_TOUR = __SHOW_TOUR__;
{TOUR_JS}
{HOME_TOUR_JS}
  </script>
</body>
</html>"""


# Owner-only nav icon for /review (2026-10-04). Unlike the funding prototype's old link this one is NOT gated on
# FUNDING_PROTO: the news queue it leads to is read from Supabase and is there in every environment.
REVIEW_NAV_LINK = (
    '<a href="/review" id="review-link" class="nav-icon-btn" aria-label="Revue manuelle" '
    'title="Revue manuelle : ce qui manque à la carte">'
    '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M9 11l3 3 8-8"/><path d="M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h9"/>'
    '</svg>'
    # How many rows are waiting on /review (2026-10-05). Filled in by the home page's JS from
    # /api/review/count, never server-side: the count costs a Supabase round trip (and, with the funding
    # prototype on, a store read), and the home page is not going to wait on that to render.
    '<span id="review-badge" aria-hidden="true"></span>'
    '</a>'
)



# The header's news strip (owner-only during the beta, see web/routes/pages.py): heading + ‹ › buttons, the
# horizontal list (the "N des M articles affichés" line under it was dropped on 2026-10-10).
NEWS_SECTION = (
    '<div id="news-section">'
    '<div id="news-header"><h2>Dernières news</h2><span class="news-header-sp"></span>'
    '<span class="news-arrows">'
    '<button id="news-prev" class="news-arrow" type="button" aria-label="News précédentes" disabled>‹</button>'
    '<button id="news-next" class="news-arrow" type="button" aria-label="News suivantes" disabled>›</button>'
    '</span></div>'
    '<div id="news-list"><div class="news-loading">Chargement des news…</div></div>'
    '</div>'
)

_SVG = ('<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{}</svg>')
_ICON_GRAPH = _SVG.format('<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/>'
                          '<path d="M8.6 13.5l6.8 4M15.4 6.5l-6.8 4"/>')
_ICON_QUEUE = _SVG.format('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>')
_ICON_REVIEW = _SVG.format('<path d="M9 11l3 3 8-8"/><path d="M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h9"/>')
_ICON_DASH = _SVG.format('<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/>'
                         '<rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/>')
_ICON_INVITES = _SVG.format('<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/>'
                            '<path d="M19 8v6M22 11h-6"/>')
_ICON_INVESTORS = _SVG.format('<path d="M12 2v20M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/>')
_ICON_TOUR = _SVG.format('<circle cx="12" cy="12" r="9"/><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 2.5-3 4.5"/>'
                         '<path d="M12 17.5h.01"/>')
_ICON_LOGOUT = _SVG.format('<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="M16 17l5-5-5-5"/><path d="M21 12H9"/>')


def nav_menu(is_owner: bool, edit_on: bool = False) -> str:
    """The mobile ☰ menu's entries (2026-10-09): the header's controls with their labels and counters, gated
    exactly like the header -- the owner's links and the edit switch are not in a member's page at all. The edit
    entry drives the header's own switch (hidden on a phone), so there is one code path for the toggle."""
    def link(href, icon, label, extra=""):
        return f'<a class="nav-menu-item" role="menuitem" href="{href}">{icon}<span>{label}</span>{extra}</a>'

    def action(name, icon, label, extra=""):
        return (f'<button class="nav-menu-item" role="menuitem" type="button" data-action="{name}">'
                f'{icon}<span>{label}</span>{extra}</button>')

    items = []
    if is_owner:
        items.append(link("/graph", _ICON_GRAPH, "Graphe complet"))
    items.append(action("queue", _ICON_QUEUE, "En attente",
                        '<span class="nav-menu-dots"><span id="nm-dot-error" class="queue-dot dot-error"></span>'
                        '<span id="nm-dot-unseen" class="queue-dot dot-unseen"></span></span>'
                        '<span class="nav-menu-count" id="nm-queue-count"></span>'))
    if is_owner:
        items.append(link("/review", _ICON_REVIEW, "Revue manuelle", '<span class="nav-menu-count" id="nm-rv-count"></span>'))
        items.append(link("/admin", _ICON_DASH, "Dashboard"))
        items.append(link("/admin/investors", _ICON_INVESTORS, "Investisseurs"))
        items.append(link("/invites", _ICON_INVITES, "Invitations"))
    items.append(action("tour", _ICON_TOUR, "Revoir le tutoriel"))
    items.append("<hr>")
    if is_owner:
        checked = "true" if edit_on else "false"
        items.append(
            f'<button class="nav-menu-item" role="menuitemcheckbox" aria-checked="{checked}" type="button" '
            f'onclick="smapToggleEdit(document.getElementById(\'edit-toggle\'))">'
            '<span>Mode édition</span><span class="nav-menu-sw" aria-hidden="true"></span></button>')
    items.append(action("logout", _ICON_LOGOUT, "Déconnexion"))
    return "\n".join("        " + i for i in items)
