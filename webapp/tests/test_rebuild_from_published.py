from copy import deepcopy

import pytest

from rebuild_from_published import SOURCE_ITEM_ID, WINDOWS, build, validate, snapshot_paths


def fixture():
    ids = ["all", "type_01", "type_02", "type_03"]
    info = {"source_item_id": SOURCE_ITEM_ID,
            "generated_at": "2026-11-17T12:00:00+00:00", "incident_type_ids": ids}
    names = [f"Neighborhood {i}" for i in range(20)]
    payloads = {
        "incident-types.json": {"types": [{"id": i} for i in ids[1:]]},
        "neighborhood-boundaries.json": {"type": "FeatureCollection", "features": [
            {"properties": {"name": name}} for name in names]},
    }
    for window in WINDOWS:
        for i in ids:
            key = f"{window}/{i}.json"
            payloads[f"summary/{key}"] = {
                "source_item_id": SOURCE_ITEM_ID,
                "snapshot_generated_at": info["generated_at"],
                "records": 11, "total_stored": 11,
                **{p: [{"count": 11}] for p in ("daily", "hours", "priorities")},
            }
            payloads[f"areas/{key}"] = {
                "eligible_records": 11, "mapped_records": 11, "unmapped_records": 0,
                "reporting_threshold": 11, "status": "ready",
                "areas": [{"name": names[0], "count": 11, "top_incident_type_count": None}],
            }
    return info, payloads


def test_rebuild_keeps_timestamp(tmp_path):
    info, data = fixture()
    build(tmp_path / "site", fetch=lambda path: deepcopy(
        info if path == "build-info.json" else data[path]))
    import json
    output = tmp_path / "site"
    assert json.loads((output / "api/build-info.json").read_text()) == info
    assert 'data-static-site="true"' in (output / "index.html").read_text()
    assert (output / "static/ems-social-preview.jpg").is_file()


def test_missing_snapshot_rejected():
    info, data = fixture()
    del data["areas/7d/all.json"]
    with pytest.raises(RuntimeError, match="Incomplete"):
        validate(info, data)


def test_mixed_snapshot_rejected():
    info, data = fixture()
    data["summary/7d/all.json"]["snapshot_generated_at"] = "2026-01-01T00:00:00+00:00"
    with pytest.raises(RuntimeError, match="Mixed"):
        validate(info, data)


def test_privacy_threshold_rejected():
    info, data = fixture()
    data["areas/30d/all.json"]["areas"][0]["count"] = 10
    with pytest.raises(RuntimeError, match="suppressed"):
        validate(info, data)


def test_bad_filter_path_rejected():
    info, _ = fixture()
    info["incident_type_ids"][1] = "../secret"
    with pytest.raises(RuntimeError, match="Invalid incident"):
        snapshot_paths(info)


def test_changed_manifest_never_writes(tmp_path):
    info, data = fixture()
    calls = iter([info, {**info, "generated_at": "2026-11-18T12:00:00+00:00"}])
    output = tmp_path / "site"
    def fetch(path):
        return next(calls) if path == "build-info.json" else deepcopy(data[path])
    with pytest.raises(RuntimeError, match="changed"):
        build(output, fetch=fetch)
    assert not output.exists()
