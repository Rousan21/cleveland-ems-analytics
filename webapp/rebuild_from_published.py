"""Build frontend assets using the last published public aggregates, without Neon.

Only retrieve the explicit aggregate endpoints emitted by export_static.py.
Never change their timestamps or publish an incomplete/empty snapshot.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
from urllib.request import Request, urlopen
from uuid import uuid4

HERE = Path(__file__).resolve().parent
PRODUCTION = "https://cleveland-ems-explorer.pages.dev"
SOURCE_ITEM_ID = "d5d71757cc73400d843c98bcb46e46b6"
WINDOWS = ("24h", "7d", "30d", "90d", "1y", "all")
HEADERS = (
    "/*\n  X-Content-Type-Options: nosniff\n"
    "  Referrer-Policy: strict-origin-when-cross-origin\n"
    "/api/*\n  Cache-Control: public, max-age=300, must-revalidate\n"
    "/static/*\n  Cache-Control: public, max-age=300, must-revalidate\n"
)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def snapshot_paths(info):
    require(info.get("source_item_id") == SOURCE_ITEM_ID, "Wrong EMS source")
    generated = info.get("generated_at")
    require(isinstance(generated, str), "Missing snapshot timestamp")
    stamp = datetime.fromisoformat(generated.replace("Z", "+00:00"))
    require(stamp.tzinfo is not None, "Snapshot timestamp must have timezone")
    ids = info.get("incident_type_ids")
    require(isinstance(ids, list) and 4 <= len(ids) <= 11 and ids[0] == "all"
            and all(isinstance(i, str) and re.fullmatch(r"type_[0-9]{2}", i)
                    for i in ids[1:])
            and len(set(ids)) == len(ids), "Invalid incident filter manifest")
    return ["incident-types.json", "neighborhood-boundaries.json"] + [
        f"{kind}/{window}/{type_id}.json"
        for window in WINDOWS for type_id in ids for kind in ("summary", "areas")
    ]


def validate(info, payloads):
    ids = info["incident_type_ids"]
    require(set(payloads) == set(snapshot_paths(info)), "Incomplete snapshot")
    types = payloads["incident-types.json"]["types"]
    require([entry["id"] for entry in types] == ids[1:], "Incident filter mismatch")
    boundaries = payloads["neighborhood-boundaries.json"]
    require(boundaries.get("type") == "FeatureCollection", "Invalid boundaries")
    names = {f["properties"]["name"] for f in boundaries["features"]}
    require(len(names) >= 20, "Incomplete neighborhood boundaries")
    for window in WINDOWS:
        for type_id in ids:
            key = f"{window}/{type_id}.json"
            summary = payloads[f"summary/{key}"]
            areas = payloads[f"areas/{key}"]
            records = summary["records"]
            require(summary.get("source_item_id") == SOURCE_ITEM_ID
                    and summary.get("snapshot_generated_at") == info["generated_at"],
                    f"Mixed or invalid snapshot: {key}")
            require(type(records) is int and records >= 0, f"Invalid record count: {key}")
            for partition in ("daily", "hours", "priorities"):
                require(sum(row["count"] for row in summary[partition]) == records,
                        f"Partition mismatch: {key} {partition}")
            require(areas["eligible_records"] == records and
                    areas["mapped_records"] + areas["unmapped_records"] == records,
                    f"Map denominator mismatch: {key}")
            require(areas.get("reporting_threshold") == 11, "Privacy threshold mismatch")
            for row in areas["areas"]:
                require(row["name"] in names and row["count"] >= 11,
                        f"Invalid or suppressed map cell: {key}")
                count = row.get("top_incident_type_count")
                require(count is None or 11 <= count <= row["count"],
                        f"Invalid or suppressed category cell: {key}")
            if window == "30d" and type_id == "all":
                require(records > 0 and summary["total_stored"] > 0
                        and areas["status"] == "ready" and bool(areas["areas"]),
                        "Refusing to publish an empty dashboard")


def fetch_json(path):
    # Unique query avoids reusing the browser/CDN's cached copy during validation.
    url = f"{PRODUCTION}/api/{path}?snapshot_check={uuid4().hex}"
    req = Request(url, headers={"Accept": "application/json", "Cache-Control": "no-cache",
                               "User-Agent": "CLE-EMS-deploy/1.0"})
    with urlopen(req, timeout=30) as response:
        raw = response.read(12 * 1024 * 1024 + 1)
    require(len(raw) <= 12 * 1024 * 1024, f"Snapshot too large: {path}")
    return json.loads(raw)


def build(output, fetch=fetch_json):
    output = Path(output)
    require(not output.exists() or not any(output.iterdir()), "Output must be empty")
    info = fetch("build-info.json")
    paths = snapshot_paths(info)
    with ThreadPoolExecutor(max_workers=8) as pool:
        payloads = dict(zip(paths, pool.map(fetch, paths)))
    require(fetch("build-info.json") == info,
            "Published snapshot changed during download; retry without deploying")
    validate(info, payloads)

    # Build only after every aggregate passes checks. Keep original timestamps.
    html = (HERE / "templates" / "index.html").read_text(encoding="utf-8")
    require(html.count("<body>") == 1, "Static-mode marker not found")
    output.mkdir(parents=True, exist_ok=True)
    (output / "index.html").write_text(
        html.replace("<body>", '<body data-static-site="true">', 1), encoding="utf-8")
    shutil.copytree(HERE / "static", output / "static")
    (output / "_headers").write_text(HEADERS, encoding="utf-8")
    for path, payload in {**payloads, "build-info.json": info}.items():
        target = output / "api" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                                     allow_nan=False), encoding="utf-8")
    print(f"Reused {len(paths)} public aggregate files from {info['generated_at']}; no database connection.")
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    build(parser.parse_args().output)
