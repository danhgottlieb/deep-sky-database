#!/usr/bin/env python3
"""Apply the December 2026 updates without replacing unrelated current records."""

import argparse
import hashlib
import json
import re
import sys
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from import_august_2026_updates import (
    NEW_FIELDS,
    build_metadata,
    index_by_name,
    json_bytes,
    load_json,
    rename_primary,
    source_to_object,
    split_aliases,
    validate_manifest_records,
    write_json,
)
from build_data import determine_catalog, should_show_historical, split_observations


REQUEST_PATH = ROOT / "data" / "december_2026_request.txt"
MANIFEST_PATH = ROOT / "data" / "december_2026_import.json"
CATALOGS_PATH = ROOT / "src" / "specialized-catalogs.json"
ARTICLES_PATH = ROOT / "src" / "article-object-mappings.json"
UPDATE_DATE = "2026-12-06"
UPDATE_DATE_TEXT = "December 6, 2026"
SECTION_SCHEMAS = {
    1: ("newObjects", NEW_FIELDS, 48),
    2: ("historicalUpdates", ("Name", "Historical"), 101),
    3: ("nicknameUpdates", ("Name", "Nickname"), 7),
    4: ("coordinateUpdates", ("Name", "RA2000", "Dec2000"), 2),
    6: ("visualUpdates", ("Name", "Visual Description"), 153),
    7: ("otherUpdates", ("Name", "Other"), 18),
}

# Confirmed with the user on 2026-12-06.
LMC_N57E_VISUAL = (
    '25" (11/11/26 - OzSky): N57E is an extremely compact emission nebula '
    "surrounding an O9-type supergiant. It appeared moderately bright (mag 13.7) "
    "and stellar at 244x and even 318x. N57E is situated on the W side of the "
    "NGC 2014 complex."
)
PRIMARY_RENAMES = [
    {"oldName": "Lyngå 7", "newName": "Lynga 7"},
    {"oldName": "NGC 6822-SC 6", "newName": "NGC 6822: SC 6"},
    {"oldName": "NGC 6822-SC 7", "newName": "NGC 6822: SC 7"},
    {"oldName": "NGC 6822-[Hubble25] VII", "newName": "NGC 6822: [Hubble25] VII"},
    {"oldName": "[Hubble25] I", "newName": "NGC 6822: [Hubble25] I"},
    {"oldName": "[Hubble25] III", "newName": "NGC 6822: [Hubble25] III"},
    {"oldName": "[Hubble25] V", "newName": "NGC 6822: [Hubble25] V"},
]
EXISTING_NEW_OBJECTS = {"LMC-N4D": "merge", "LMC-N120A": "replace"}
DEFERRED_VISUAL_UPDATES = {"S-L 71"}
NIGHT_VISION_NAMES = ["EGB 1", "Simeis 1", "Simeis 2", "LBN 646"]


def parse_section(text, fields, expected_count, label):
    start = re.search(r'^[^"\u201c\u201d\r\n\u00f7]+\u00f7', text, re.MULTILINE)
    if start is None:
        raise ValueError(f"{label}: no records found")
    chunks = text[start.start():].split("\u00bf")
    if chunks[-1].strip():
        raise ValueError(f"{label}: text remains after the final record terminator")
    records = []
    for number, chunk in enumerate(chunks[:-1], 1):
        values = [value.strip() for value in chunk.strip().split("\u00f7")]
        if len(values) != len(fields):
            raise ValueError(
                f"{label}: record {number} has {len(values)} fields, expected {len(fields)}"
            )
        records.append(dict(zip(fields, values)))
    validate_manifest_records(records, fields, expected_count, label)
    return records


def correct_request_text(text):
    """Apply the user-confirmed source corrections to the original request."""
    marker = "\n\nLMC-N57B\u00f7"
    start = text.index("LMC-N57E\u00f7")
    split_at = text.index(marker, start)
    if "\u00bf" in text[start:split_at]:
        raise ValueError("LMC-N57E correction no longer applies")
    text = text[:split_at] + "\u00f7" + LMC_N57E_VISUAL + "\u00bf" + text[split_at:]
    return text


def parse_request(request_path):
    raw = request_path.read_text(encoding="utf-8")
    text = correct_request_text(raw)
    headers = list(re.finditer(r"^\s*(\d+)\)\s*", text, re.MULTILINE))
    if [int(header.group(1)) for header in headers] != list(range(1, 10)):
        raise ValueError("Request must contain sections 1 through 9 exactly once")
    sections = {
        int(header.group(1)): text[
            header.end():headers[index + 1].start() if index + 1 < len(headers) else len(text)
        ]
        for index, header in enumerate(headers)
    }
    manifest = {
        "schemaVersion": 1,
        "updateDate": UPDATE_DATE,
        "sources": {
            "request": {
                "file": request_path.name,
                "sha256": hashlib.sha256(request_path.read_bytes()).hexdigest(),
            },
        },
        "confirmedDecisions": {
            "LMC-N57E": "Visual description supplied by the user",
            "SMC-N66B": "Replace N66A with N66B in the visual description",
            "NGC 6822-SC 7": "Rename to NGC 6822: SC 7 (request said SC 67)",
            "LMC-N4D": "Merge into existing record, keep 2002 observation and history",
            "LMC-N120A": "Replace existing SNR record with the new emission-knot record",
            "S-L 71": "Not in database; deferred until the user supplies a full record",
        },
    }
    for section, (key, fields, count) in SECTION_SCHEMAS.items():
        manifest[key] = parse_section(sections[section], fields, count, key)
    for record in manifest["newObjects"]:
        if record["Name"] == "SMC-N66B":
            if "N66A" not in record["Visual Description"]:
                raise ValueError("SMC-N66B correction no longer applies")
            record["Visual Description"] = record["Visual Description"].replace("N66A", "N66B")
    manifest["deferredVisualUpdates"] = [
        record for record in manifest["visualUpdates"]
        if record["Name"] in DEFERRED_VISUAL_UPDATES
    ]
    manifest["visualUpdates"] = [
        record for record in manifest["visualUpdates"]
        if record["Name"] not in DEFERRED_VISUAL_UPDATES
    ]
    manifest["primaryRenames"] = deepcopy(PRIMARY_RENAMES)
    manifest["nightVisionNames"] = list(NIGHT_VISION_NAMES)
    listed = [name.strip() for name in sections[8].partition(":")[2].strip().split(",")]
    if listed != NIGHT_VISION_NAMES:
        raise ValueError(f"Night Vision list differs from the request: {listed}")
    return manifest


def unique_object(names, name):
    matches = names.get(name.casefold(), [])
    if len(matches) != 1:
        raise ValueError(f"Primary designation {name!r} resolves to {len(matches)} records")
    return matches[0]


def merge_aliases(*values):
    merged = []
    for value in values:
        for alias in split_aliases(value):
            if alias.casefold() not in {item.casefold() for item in merged}:
                merged.append(alias)
    return " = ".join(merged)


def merge_existing(existing, incoming):
    merged = deepcopy(existing)
    for key in ("type", "nickname", "class", "size", "pa", "vmag", "bmag", "sb", "con"):
        if incoming[key]:
            merged[key] = incoming[key]
    for key in ("ra", "dec"):
        # Keep the more precise existing coordinate when the new one is a prefix.
        if incoming[key] and not existing[key].startswith(incoming[key]):
            merged[key] = incoming[key]
    merged["other"] = merge_aliases(incoming["other"], existing["other"])
    for key in ("discoveryDate", "historical"):
        if incoming[key]:
            merged[key] = incoming[key]
    merged["showHistorical"] = should_show_historical(merged["name"], merged["catalog"]) and bool(
        merged["historical"]
    )
    merged["observations"] = incoming["observations"] + [
        obs for obs in existing["observations"] if obs not in incoming["observations"]
    ]
    return merged


def apply_updates(objects, catalog_manifest, article_manifest, manifest):
    before_state = objects
    objects = deepcopy(objects)
    catalog_manifest = deepcopy(catalog_manifest)
    article_manifest = deepcopy(article_manifest)
    before_records = len(objects)
    before_observations = sum(len(obj["observations"]) for obj in objects)
    names = index_by_name(objects)
    touched = set()

    inserted, merged, replaced = [], [], []
    for record in manifest["newObjects"]:
        incoming = source_to_object(record)
        matches = names.get(record["Name"].casefold(), [])
        action = EXISTING_NEW_OBJECTS.get(record["Name"])
        if not matches:
            if action:
                raise ValueError(f"Expected existing record for {record['Name']}")
            objects.append(incoming)
            inserted.append(record["Name"])
        elif action == "merge":
            index = objects.index(unique_object(names, record["Name"]))
            objects[index] = merge_existing(objects[index], incoming)
            merged.append(record["Name"])
        elif action == "replace":
            index = objects.index(unique_object(names, record["Name"]))
            objects[index] = incoming
            replaced.append(record["Name"])
        else:
            raise ValueError(f"New-object primary designation already exists: {record['Name']}")
        names = index_by_name(objects)
        touched.add(record["Name"])

    renames = {}
    for rename in manifest["primaryRenames"]:
        old_name, new_name = rename["oldName"], rename["newName"]
        if not rename_primary(objects, old_name, new_name):
            raise ValueError(f"Rename already applied: {old_name}")
        obj = unique_object(index_by_name(objects), new_name)
        obj["other"] = merge_aliases(old_name, obj["other"])
        obj["showHistorical"] = should_show_historical(new_name, obj["catalog"]) and bool(
            obj["historical"]
        )
        renames[old_name] = new_name
        touched.add(new_name)

    names = index_by_name(objects)
    for record in manifest["nicknameUpdates"]:
        unique_object(names, record["Name"])["nickname"] = record["Nickname"]
        touched.add(record["Name"])
    for record in manifest["coordinateUpdates"]:
        obj = unique_object(names, record["Name"])
        obj["ra"], obj["dec"] = record["RA2000"], record["Dec2000"]
        touched.add(record["Name"])
    for record in manifest["historicalUpdates"]:
        obj = unique_object(names, record["Name"])
        obj["historical"] = record["Historical"]
        obj["showHistorical"] = should_show_historical(obj["name"], obj["catalog"]) and bool(
            record["Historical"]
        )
        touched.add(record["Name"])
    visual_delta = 0
    for record in manifest["visualUpdates"]:
        obj = unique_object(names, record["Name"])
        before = len(obj["observations"])
        obj["observations"] = split_observations(record["Visual Description"])
        if record["Visual Description"] and not obj["observations"]:
            raise ValueError(f"No observations parsed for {record['Name']}")
        visual_delta += len(obj["observations"]) - before
        touched.add(record["Name"])
    for record in manifest["otherUpdates"]:
        unique_object(names, record["Name"])["other"] = record["Other"]
        touched.add(record["Name"])

    for group in catalog_manifest["catalogs"] + article_manifest["articles"]:
        group["objectNames"] = [renames.get(name, name) for name in group["objectNames"]]
        if len(group["objectNames"]) != len(set(group["objectNames"])):
            raise ValueError(f"Renames produced duplicate catalog members: {group['id']}")
        for name in group["objectNames"]:
            unique_object(names, name)

    night_vision = [c for c in catalog_manifest["catalogs"] if c["id"] == "night-vision"]
    if len(night_vision) != 1:
        raise ValueError("Expected exactly one Night Vision catalog")
    night_vision = night_vision[0]
    added_night_vision = []
    for name in manifest["nightVisionNames"]:
        unique_object(names, name)
        if name not in night_vision["objectNames"]:
            night_vision["objectNames"].append(name)
            added_night_vision.append(name)
    night_vision["sourceCount"] = (
        len(night_vision["objectNames"]) + len(night_vision["unmatchedDesignations"])
    )
    night_vision["statedCount"] = night_vision["sourceCount"]

    original = {obj["name"]: obj for obj in before_state}
    for obj in objects:
        if obj["name"] not in touched and original.get(obj["name"]) != obj:
            raise ValueError(f"The import changed an unrelated record: {obj['name']}")
    if len(objects) != before_records + len(inserted):
        raise ValueError("Record count does not match inserted objects")

    total_observations = sum(len(obj["observations"]) for obj in objects)
    summary = {
        "inserted": inserted,
        "merged": merged,
        "replaced": replaced,
        "renamed": renames,
        "historicalUpdateCount": len(manifest["historicalUpdates"]),
        "nicknameUpdateCount": len(manifest["nicknameUpdates"]),
        "coordinateUpdateCount": len(manifest["coordinateUpdates"]),
        "visualUpdateCount": len(manifest["visualUpdates"]),
        "visualObservationDelta": visual_delta,
        "otherUpdateCount": len(manifest["otherUpdates"]),
        "deferredVisualUpdates": [r["Name"] for r in manifest["deferredVisualUpdates"]],
        "nightVisionAdded": added_night_vision,
        "nightVisionCount": night_vision["sourceCount"],
        "before": {"totalRecords": before_records, "totalObservations": before_observations},
        "totalRecords": len(objects),
        "totalObservations": total_observations,
        "touchedNames": sorted(touched),
    }
    return objects, catalog_manifest, article_manifest, summary


def write_pretty_json(path, value):
    line_ending = "\r\n" if path.exists() and b"\r\n" in path.read_bytes() else "\n"
    write_json(path, value, indent=2, line_ending=line_ending)


def update_html(records, observations, dry_run):
    records_text, observations_text = f"{records:,}", f"{observations:,}"
    replacements = {
        ROOT / "src" / "index.html": [
            (r'(id="stat-records">)[\d,]+(<)', rf"\g<1>{records_text}\2"),
            (r'(id="stat-observations">)[\d,]+(<)', rf"\g<1>{observations_text}\2"),
        ],
        ROOT / "src" / "explorer" / "index.html": [
            (
                r"Search and explore [\d,]+ deep sky objects with [\d,]+ detailed",
                f"Search and explore {records_text} deep sky objects with "
                f"{observations_text} detailed",
            ),
            (r"Database updated on [A-Z][a-z]+ \d{1,2}, \d{4}\.",
             f"Database updated on {UPDATE_DATE_TEXT}."),
        ],
    }
    for path, rules in replacements.items():
        text = path.read_bytes().decode("utf-8")
        for pattern, replacement in rules:
            text, count = re.subn(pattern, replacement, text)
            if count != 1:
                raise ValueError(f"{path.name}: expected one match for {pattern!r}, got {count}")
        if not dry_run:
            path.write_bytes(text.encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    manifest = parse_request(REQUEST_PATH)

    objects = load_json(ROOT / "data" / "data.json")
    if objects != load_json(ROOT / "src" / "data.json"):
        raise ValueError("Canonical and published data copies differ; no changes written")
    metadata = load_json(ROOT / "data" / "metadata.json")
    if metadata != load_json(ROOT / "src" / "metadata.json"):
        raise ValueError("Canonical and published metadata copies differ; no changes written")
    if metadata["lastUpdated"] >= UPDATE_DATE:
        raise ValueError("December updates appear to be applied already; refusing to replay")

    catalogs = load_json(CATALOGS_PATH)
    articles = load_json(ARTICLES_PATH)
    updated, updated_catalogs, updated_articles, summary = apply_updates(
        objects, catalogs, articles, manifest
    )
    new_metadata = build_metadata(updated, UPDATE_DATE)
    update_html(summary["totalRecords"], summary["totalObservations"], args.dry_run)
    if not args.dry_run:
        for directory in ("data", "src"):
            write_json(ROOT / directory / "data.json", updated)
            write_pretty_json(ROOT / directory / "metadata.json", new_metadata)
        if updated_catalogs != catalogs:
            write_pretty_json(CATALOGS_PATH, updated_catalogs)
        if updated_articles != articles:
            write_pretty_json(ARTICLES_PATH, updated_articles)
        manifest["summary"] = summary
        write_pretty_json(MANIFEST_PATH, manifest)
    printable = {k: v for k, v in summary.items() if k != "touchedNames"}
    print(json.dumps({"dryRun": args.dry_run, **printable}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
