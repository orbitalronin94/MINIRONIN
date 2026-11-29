#!/usr/bin/env python3
"""Acquire only territorially cleared classic anarchist texts for MINIRONIN."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "data/anarchist/SOURCES.jsonl"
START = re.compile(r"\*\*\* START OF THE PROJECT GUTENBERG EBOOK .*?\*\*\*", re.I)
END = re.compile(r"\*\*\* END OF THE PROJECT GUTENBERG EBOOK", re.I)


def clean_gutenberg(raw: bytes) -> str:
    text = raw.decode("utf-8-sig", errors="strict").replace("\r\n", "\n").replace("\r", "\n")
    start = START.search(text)
    end = END.search(text)
    if not start or not end or end.start() <= start.end():
        raise ValueError("Missing or malformed Project Gutenberg start/end markers")
    body = text[start.end():end.start()].strip()
    body = re.sub(r"\n{4,}", "\n\n\n", body)
    if len(body) < 10_000:
        raise ValueError(f"Suspiciously short book body: {len(body)} characters")
    return body


def download_source(row):
    request = urllib.request.Request(
        row["plain_text_url"],
        headers={"User-Agent": "MINIRONIN-research-corpus/1.0 (GitHub Actions; source attribution retained)"},
    )
    last_error = None
    for attempt in range(8):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return row, response.read(), None
        except Exception as exc:
            last_error = exc
            status = getattr(exc, "code", None)
            if status is not None and status < 500 and status != 429:
                break
            if attempt < 7:
                delay = min(90, 3 * (2 ** attempt))
                print(f"RETRY_SOURCE id={row['id']} attempt={attempt+1}/8 wait_s={delay} error={exc}", flush=True)
                time.sleep(delay)
    return row, None, str(last_error)

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="data/inherited/anarchist-library")
    args = parser.parse_args()
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    rows = [json.loads(line) for line in SOURCES.read_text(encoding="utf-8").splitlines() if line.strip()]
    approved = [row for row in rows if row.get("rights_status") == "approved_for_spain_training"]
    if not approved:
        raise SystemExit("No territorially approved anarchist sources in SOURCES.jsonl")
    manifest = {
        "schema": "minironin-anarchist-library-acquisition-v1",
        "scope": "Only sources explicitly marked approved_for_spain_training are downloaded.",
        "rights_policy": "Project Gutenberg's US public-domain notice is not treated as worldwide clearance. The registry records a separate Spain term assessment; review and exclude separately credited third-party matter.",
        "sources": [],
    }
    failures = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for row, raw, error in pool.map(download_source, approved):
            if error:
                failures.append({"id": row["id"], "title": row["title"], "error": error})
                print(f"SOURCE_DOWNLOAD_SKIPPED id={row['id']} error={error}", flush=True)
                continue
            body = clean_gutenberg(raw)
            tokens = row.get("semantic_token_ids", [])
            tagged = " ".join(f"[{token}]" for token in tokens) + "\n\n" + body + "\n"
            slug = re.sub(r"[^a-z0-9]+", "-", row["id"].lower()).strip("-")
            destination = output / f"{slug}.txt"
            destination.write_text(tagged, encoding="utf-8")
            digest = hashlib.sha256(destination.read_bytes()).hexdigest()
            manifest["sources"].append({
                "id": row["id"],
                "title": row["title"],
                "author": row["author"],
                "translator": row.get("translator"),
                "language": row["language"],
                "upstream_url": row["url"],
                "download_url": row["plain_text_url"],
                "rights_status": row["rights_status"],
                "license_note": row["license"],
                "tradition": row.get("tradition", []),
                "concepts": row.get("concepts", []),
                "semantic_token_ids": tokens,
                "path": destination.name,
                "bytes": destination.stat().st_size,
                "characters": len(tagged),
                "sha256": digest,
                "upstream_sha256": hashlib.sha256(raw).hexdigest(),
            })
            print(json.dumps(manifest["sources"][-1], ensure_ascii=False))
    # Keep authored Spanish curatorial syntheses even when Gutenberg is temporarily unavailable.
    curated_dir = output / "curated"
    curated_count = 0
    for path in sorted(curated_dir.glob("*.md")):
        raw_text = path.read_text(encoding="utf-8")
        front = raw_text.split("---", 2)[1] if raw_text.startswith("---") else ""
        metadata = {}
        for line in front.splitlines():
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            metadata[key.strip()] = value.strip().strip('"')
        manifest["sources"].append({
            "id": "CURATED-" + path.stem.upper(),
            "title": metadata.get("title", path.stem),
            "author": metadata.get("author_reference"),
            "language": metadata.get("language", "es"),
            "upstream_url": metadata.get("source_url"),
            "rights_status": "original_curatorial_synthesis_source_text_not_reproduced",
            "license_note": "Original curatorial synthesis in MINIRONIN repository; source text is not reproduced. Source rights remain separate.",
            "document_type": metadata.get("document_type", "original_curatorial_synthesis"),
            "source_text_reproduced": False,
            "path": "curated/" + path.name,
            "bytes": path.stat().st_size,
            "characters": len(raw_text),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        })
        curated_count += 1
    manifest["download_failures"] = failures
    manifest["curated_syntheses_included"] = curated_count
    manifest["downloaded_source_texts"] = len(manifest["sources"]) - curated_count
    manifest["total_documents"] = len(manifest["sources"])
    manifest["total_bytes"] = sum(x["bytes"] for x in manifest["sources"])
    (output / "ANARCHIST-LIBRARY-MANIFEST.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if len(manifest["sources"]) < 2:
        raise SystemExit("Expected at least two approved source texts or authored curated syntheses")
    print(json.dumps({"acquired": len(manifest["sources"]), "bytes": manifest["total_bytes"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
