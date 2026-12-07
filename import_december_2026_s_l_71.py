#!/usr/bin/env python3
"""Add S-L 71, the December 2026 object deferred until its full record arrived."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from import_august_2026_updates import NEW_FIELDS, build_metadata, index_by_name, load_json, source_to_object, write_json
from import_december_2026_updates import (
    MANIFEST_PATH,
    UPDATE_DATE,
    parse_section,
    update_html,
    write_pretty_json,
)

RECORD_PATH = ROOT / "data" / "december_2026_s_l_71.txt"


def main():
    record = parse_section(RECORD_PATH.read_text(encoding="utf-8"), NEW_FIELDS, 1, "S-L 71")[0]
    if record["Name"] != "S-L 71":
        raise ValueError("Expected the S-L 71 record")
    manifest = load_json(MANIFEST_PATH)
    deferred = {r["Name"]: r for r in manifest["deferredVisualUpdates"]}
    if deferred.get("S-L 71", {}).get("Visual Description") != record["Visual Description"]:
        raise ValueError("S-L 71 description differs from the deferred section 6 text")

    objects = load_json(ROOT / "data" / "data.json")
    if objects != load_json(ROOT / "src" / "data.json"):
        raise ValueError("Canonical and published data copies differ")
    if index_by_name(objects).get("s-l 71"):
        raise ValueError("S-L 71 already exists; refusing to add it again")
    obj = source_to_object(record)
    objects.append(obj)

    metadata = build_metadata(objects, UPDATE_DATE)
    update_html(metadata["totalRecords"], metadata["totalObservations"], False)
    for directory in ("data", "src"):
        write_json(ROOT / directory / "data.json", objects)
        write_pretty_json(ROOT / directory / "metadata.json", metadata)
    manifest["supplementalObjects"] = [record]
    manifest["deferredVisualUpdates"] = []
    manifest["summary"]["inserted"].append("S-L 71")
    manifest["summary"]["deferredVisualUpdates"] = []
    manifest["summary"]["totalRecords"] = metadata["totalRecords"]
    manifest["summary"]["totalObservations"] = metadata["totalObservations"]
    write_pretty_json(MANIFEST_PATH, manifest)
    print(json.dumps({k: metadata[k] for k in ("totalRecords", "totalObservations", "lastUpdated")}))


if __name__ == "__main__":
    main()
