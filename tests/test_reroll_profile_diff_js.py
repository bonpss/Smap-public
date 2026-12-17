import json
import re
import shutil
import subprocess

import pytest

from web.templates.edit import REROLL_PANEL

NODE = shutil.which("node")


def _diff(baseline, candidate):
    src = REROLL_PANEL
    pieces = [re.search(r"const FIELD_LABELS = \{[\s\S]*?\};", src).group(0),
              re.search(r"const BASELINE_ALIAS = .*?;", src).group(0),
              re.search(r"function fmtVal\(v\) \{[\s\S]*?\n    \}", src).group(0),
              re.search(r"function diffRows\(baseline, candidate\) \{[\s\S]*?\n    \}", src).group(0)]
    js = ("const stripEmDashes = s => s;\n" + "\n".join(pieces)
          + f"\nprocess.stdout.write(diffRows({json.dumps(baseline)}, {json.dumps(candidate)}));")
    return subprocess.run([NODE, "-e", js], capture_output=True, text=True, check=True).stdout


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_empty_candidate_field_is_not_shown_as_a_change():
    # apply_startup_reroll_profile drops empty values, so "France → n.c." would announce a change that never happens
    out = _diff({"country": "France", "founding_year": 2020}, {"country": None, "founding_year": 2021})
    assert "Pays" not in out and "n.c." not in out
    assert "2020" in out and "2021" in out
