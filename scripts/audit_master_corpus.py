#!/usr/bin/env python3
"""Read-only inventory and audit of the frozen master corpus."""
import csv, gzip, json, re, zipfile
from collections import Counter
from pathlib import PurePosixPath

MASTER = "master-package.zip"
OUT = "audit-report"
TEXT_EXT = {".jsonl", ".json", ".txt", ".md", ".csv", ".tsv", ".yaml", ".yml", ".xml", ".html", ".rst"}
LEGACY = [
    ("minironin_identity", re.compile(r"\b(?:eres|soy|you are|i am)\s+(?:el\s+)?minironin\b", re.I)),
    ("lumen_identity", re.compile(r"\b(?:eres|soy|you are|i am)\s+(?:el\s+)?lumen\b", re.I)),
    ("roninia_identity", re.compile(r"\b(?:eres|soy|you are|i am)\s+(?:el\s+)?roninia\b", re.I)),
    ("dense_10m_architecture", re.compile(r"(?:9[.,]974[.,]288|10\s*(?:m|millones?)\s*(?:de\s*)?par[aá]metros|10m\s+parameters|dense.{0,30}10m)", re.I)),
    ("old_architecture_instruction", re.compile(r"(?:system\s*prompt|system_prompt|instrucci[oó]n(?:es)?\s+del\s+sistema).{0,100}(?:minironin|roninia|lumen|10m|100m)", re.I)),
    ("model_specific_instruction", re.compile(r"(?:modelo|model|checkpoint|tokenizer|tokenizador).{0,100}(?:minironin|roninia|lumen|wise-ronin|heretic-ronin)", re.I)),
]
PATH_SPLIT = re.compile(r"(^|[/_.-])(holdout|eval(?:uation)?|test|benchmark|validation|valid|dev)([/_.-]|$)", re.I)
SPLIT_KEYS = {"split", "partition", "dataset_split", "data_split"}


def flatten(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for value in obj.values():
            yield from flatten(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from flatten(value)


def split_markers(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key.lower() in SPLIT_KEYS and isinstance(value, str):
                label = value.strip().lower()
                if re.search(r"\b(holdout|eval(?:uation)?|test|benchmark|validation|valid|dev)\b", label):
                    yield key, label
            yield from split_markers(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from split_markers(value)


def inspect_text_stream(stream, suffix, package, path, hits, split_report, counts):
    for line_no, raw in enumerate(stream, 1):
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError:
            counts["decode_errors"] += 1
            continue
        if not line.strip():
            continue
        counts["text_lines"] += 1
        candidate = line
        if suffix in {".jsonl", ".json"}:
            try:
                obj = json.loads(line)
                candidate = " ".join(flatten(obj))
                for key, label in split_markers(obj):
                    counts["content_split_rows"] += 1
                    split_report.writerow([package, path, line_no, key, label, candidate[:500].replace("\\n", " ")])
            except Exception:
                if suffix == ".jsonl":
                    counts["json_parse_errors"] += 1
        for label, pattern in LEGACY:
            if pattern.search(candidate):
                counts["legacy_hits"] += 1
                hits.writerow([package, path, line_no, label, candidate[:700].replace("\\n", " ")])
        if line_no % 2_000_000 == 0:
            print(f"AUDIT_PROGRESS archive={package} file={path} lines={line_no}", flush=True)


def scan_member(zf, member, package, hits, inventory, quarantine, split_report, counts, prefix="", depth=0):
    path = f"{prefix}{member.filename}"
    suffix = PurePosixPath(member.filename).suffix.lower()
    is_quarantine = bool(PATH_SPLIT.search(path))
    counts["files_seen"] += 1
    counts["extensions"][suffix or "[no_extension]"] += 1
    if is_quarantine:
        counts["quarantine_files"] += 1
        quarantine.writerow([package, path, member.file_size, suffix])

    base_suffix = suffix
    if suffix == ".gz":
        base_suffix = PurePosixPath(member.filename[:-3]).suffix.lower()
        scan_status = "scanned_gzip_text" if base_suffix in TEXT_EXT else "gzip_unknown_payload"
    elif suffix in TEXT_EXT:
        scan_status = "scanned_text"
    elif suffix == ".zip":
        scan_status = "nested_archive_recursed" if depth < 3 else "nested_archive_depth_limit"
        counts["nested_archives"] += 1
    else:
        scan_status = "not_scanned_format_or_too_large"
    inventory.writerow([package, path, suffix, member.file_size, member.compress_size, is_quarantine, scan_status])

    if suffix == ".zip" and depth < 3:
        try:
            with zf.open(member) as nested_stream:
                with zipfile.ZipFile(nested_stream) as nested_zip:
                    for child in nested_zip.infolist():
                        if not child.is_dir():
                            scan_member(nested_zip, child, package, hits, inventory, quarantine,
                                        split_report, counts, prefix=path + "::", depth=depth + 1)
            counts["nested_archives_scanned"] += 1
        except Exception as exc:
            counts["read_errors"] += 1
            hits.writerow([package, path, 0, "NESTED_ARCHIVE_READ_ERROR", str(exc)[:700]])
        return

    if scan_status not in {"scanned_text", "scanned_gzip_text"}:
        return
    try:
        with zf.open(member) as raw_stream:
            if suffix == ".gz":
                with gzip.GzipFile(fileobj=raw_stream, mode="rb") as decoded:
                    inspect_text_stream(decoded, base_suffix, package, path, hits, split_report, counts)
                counts["gzip_files_scanned"] += 1
            else:
                inspect_text_stream(raw_stream, suffix, package, path, hits, split_report, counts)
    except Exception as exc:
        counts["read_errors"] += 1
        hits.writerow([package, path, 0, "READ_ERROR", str(exc)[:700]])


def main():
    import os
    os.makedirs(OUT, exist_ok=True)
    counts = {
        "files_seen": 0, "text_lines": 0, "legacy_hits": 0,
        "quarantine_files": 0, "content_split_rows": 0,
        "read_errors": 0, "decode_errors": 0, "json_parse_errors": 0, "nested_archives": 0, "nested_archives_scanned": 0, "gzip_files_scanned": 0,
        "extensions": Counter(),
    }
    with zipfile.ZipFile(MASTER) as outer:
        nested = [item for item in outer.infolist() if item.filename.lower().endswith(".zip")]
        if not nested:
            raise RuntimeError("Master artifact contains no nested ZIP archives")
        with (
            open(f"{OUT}/legacy-model-candidates.csv", "w", newline="", encoding="utf-8") as hf,
            open(f"{OUT}/inventory.csv", "w", newline="", encoding="utf-8") as inf,
            open(f"{OUT}/quarantine-files.csv", "w", newline="", encoding="utf-8") as qf,
            open(f"{OUT}/content-split-candidates.csv", "w", newline="", encoding="utf-8") as sf,
        ):
            hits = csv.writer(hf); hits.writerow(["package", "path", "line", "candidate_type", "sample"])
            inventory = csv.writer(inf); inventory.writerow(["package", "path", "suffix", "bytes", "compressed_bytes", "quarantine_by_path", "scan_status"])
            quarantine = csv.writer(qf); quarantine.writerow(["package", "path", "bytes", "suffix"])
            split_report = csv.writer(sf); split_report.writerow(["package", "path", "line", "field", "split_value", "sample"])
            for item in nested:
                print(f"AUDIT_ARCHIVE_START {item.filename} bytes={item.file_size}", flush=True)
                with outer.open(item) as nested_stream:
                    with zipfile.ZipFile(nested_stream) as zf:
                        for member in zf.infolist():
                            if not member.is_dir():
                                scan_member(zf, member, item.filename, hits, inventory, quarantine, split_report, counts)
                print(f"AUDIT_ARCHIVE_DONE {item.filename}", flush=True)

    counts["extensions"] = dict(sorted(counts["extensions"].items()))
    counts["reports"] = {
        "legacy_candidates": f"{OUT}/legacy-model-candidates.csv",
        "inventory": f"{OUT}/inventory.csv",
        "quarantine_paths": f"{OUT}/quarantine-files.csv",
        "content_split_candidates": f"{OUT}/content-split-candidates.csv",
    }
    counts["policy"] = (
        "Read-only recursive scan. Gzip text and nested ZIP members are scanned. "
         "Unknown binary/columnar payloads remain unscanned and must not be approved automatically. "
        "Historical mentions are not auto-rewritten."
    )
    with open(f"{OUT}/summary.json", "w", encoding="utf-8") as f:
        json.dump(counts, f, ensure_ascii=False, indent=2)
    print("CORPUS_AUDIT_RESULT " + json.dumps(counts, ensure_ascii=False, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
