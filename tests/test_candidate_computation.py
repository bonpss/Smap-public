def test_compute_ingest_candidates_extracts_and_scores_without_writes(monkeypatch):
    import main

    payload = {
        "name": "Example", "website": "https://example.test", "logo_url": "https://example.test/logo.png",
        "sector_confidences": {"x": 0.9}, "subsector_confidences": {"y": 0.8},
    }
    proposals = [{"name": "Peer", "link_type": True, "assessment": {"problem": 0.8}}]
    calls = []

    def extract(*args, **kwargs):
        calls.append("extract")
        return payload.copy()

    def compare(data):
        calls.append(("compare", data.copy()))
        return proposals

    def forbidden(*args, **kwargs):
        raise AssertionError("candidate computation must not persist or fetch assets")

    monkeypatch.setattr(main, "extract", extract)
    monkeypatch.setattr(main, "compare_links", compare)
    monkeypatch.setattr(main, "save_startup", forbidden)
    monkeypatch.setattr(main, "save_links", forbidden)
    monkeypatch.setattr(main, "fetch_and_save_favicon", forbidden)
    monkeypatch.setattr(main, "fetch_and_save_real_logo", forbidden)

    data, scored = main.compute_ingest_candidates(
        "offline markdown", [], None, "https://example.test", startup_id="startup-1"
    )

    assert calls[0] == "extract"
    assert calls[1][0] == "compare"
    assert calls[1][1]["id"] == "startup-1"
    assert scored is proposals
    assert data["name"] == "Example"
    assert data["sub_subsectors"] == []
    assert "logo_url" not in data
    assert data["proposed_logo_url"] == "https://example.test/logo.png"
    assert "sector_confidences" not in data
    assert "subsector_confidences" not in data
