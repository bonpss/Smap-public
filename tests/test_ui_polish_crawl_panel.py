"""The owner's « Nouvelles startups du portefeuille » box stays hidden until a crawl has something to show."""
import json
import re
import shutil
import subprocess

import pytest

from web.templates.investor import INVESTOR_PAGE_HTML

NODE = shutil.which("node")


@pytest.mark.skipif(not NODE, reason="node not installed")
def test_crawl_panel_hidden_until_the_crawl_starts(tmp_path):
    fn = re.search(r"function renderPortfolioCrawl\(data\) \{[\s\S]*?\n\}\n", INVESTOR_PAGE_HTML).group(0)
    script = tmp_path / "crawl.js"
    script.write_text("""
const els = {}, handlers = {};
function el(id) { return els[id] || (els[id] = { id, hidden: true, textContent: "", innerHTML: "", disabled: false,
  setAttribute() {}, querySelectorAll() { return []; },
  addEventListener(type, fn) { handlers[id + ":" + type] = fn; } }); }
const document = { getElementById: el };
const escapeHtml = s => String(s);
const INVESTOR_SLUG = "fonds-zeta";
globalThis.fetch = async () => ({ ok: true, json: async () => ({ crawl_id: "c1", proposals: [] }) });
""" + fn + """
(async () => {
  renderPortfolioCrawl({ can_crawl_portfolio: true });
  const out = { initial: el("portfolio-crawl-panel").hidden, control: el("portfolio-crawl-control").hidden };
  await handlers["portfolio-crawl-button:click"]();
  out.afterCrawl = el("portfolio-crawl-panel").hidden;
  out.status = el("portfolio-crawl-status").textContent;
  handlers["portfolio-crawl-cancel:click"]();
  out.afterCancel = el("portfolio-crawl-panel").hidden;
  console.log(JSON.stringify(out));
})();
""", encoding="utf-8")
    out = json.loads(subprocess.run([NODE, str(script)], capture_output=True, text=True, check=True).stdout)
    assert out == {"initial": True, "control": False, "afterCrawl": False,
                   "status": "Aucune nouvelle startup candidate.", "afterCancel": True}
