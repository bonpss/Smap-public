"""The owner investor admin page must emit parseable inline JavaScript."""
import re
import shutil
import subprocess

import pytest

from web.templates.admin import ADMIN_INVESTORS_HTML

NODE = shutil.which("node")


def test_angel_selection_owns_the_shared_merge_state():
    """Selecting an angel must not keep a fund's stale merge target or success message."""
    assert "let angelRows = {};" in ADMIN_INVESTORS_HTML
    assert "selectedRow = angelRows[String(angelSelectedId)] || null;" in ADMIN_INVESTORS_HTML
    assert "document.getElementById(\"angel-success\").textContent = \"\";" in ADMIN_INVESTORS_HTML
    assert "document.getElementById(\"angel-error\").textContent = \"\";" in ADMIN_INVESTORS_HTML
    assert "angelNameEl.value = name;" in ADMIN_INVESTORS_HTML
    assert "selectedRow = null;\n    typedName = \"\";" in ADMIN_INVESTORS_HTML


def test_admin_investor_page_inline_scripts_parse(tmp_path):
    if NODE is None:
        pytest.skip("node not installed")
    scripts = re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", ADMIN_INVESTORS_HTML)
    assert scripts
    for index, body in enumerate(scripts):
        if not body.strip():
            continue
        path = tmp_path / f"investor_admin_{index}.js"
        path.write_text(body)
        result = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, f"inline script {index}: {result.stderr}"
