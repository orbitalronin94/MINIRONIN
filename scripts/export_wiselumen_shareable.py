#!/usr/bin/env python3
"""Create the rights-filtered WISELUMEN export from a completed unified corpus artifact."""
from __future__ import annotations
import argparse, gzip, hashlib, json, re
from collections import Counter
from pathlib import Path

EVAL_SPLITS={"holdout","eval","evaluation","test","tests","benchmark","benchmarks","validation","valid","dev"}
EVAL_PATH=re.compile(r"(^|/)(holdout|eval|evaluation|benchmark|benchmarks|test|tests|validation|valid|dev)(/|[-_.])",re.I)

def sha256_file(path:Path)->str:
    h=hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(8*1024*1024),b""):
            h.update(chunk)
    return h.hexdigest()

def is_eval(row,path):
    if EVAL_PATH.search(path):
        return True
    meta=row.get("metadata") if isinstance(row.get("metadata"),dict) else {}
    for key in ("split","partition","subset","usage","purpose","set"):
        value=meta.get(key)
        if isinstance(value,str) and value.strip().casefold() in EVAL_SPLITS:
            return True
    return False

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--input",required=True)
    p.add_argument("--sources",required=True)
    p.add_argument("--manifest",required=True)
    p.add_argument("--out-dir",required=True)
    a=p.parse_args()
    source_path=Path(a.sources)
    source=json.loads(source_path.read_text(encoding="utf-8"))
    library_path=Path(a.manifest)
    library=json.loads(library_path.read_text(encoding="utf-8"))
    if library.get("schema_version")!=2 or library.get("artifact_id")!="minironin-library-v2":
        raise RuntimeError("Unexpected WISELUMEN shareable library manifest")
    if source.get("library_artifact_id")!="minironin-library-v2":
        raise RuntimeError("Unified corpus artifact was not built from MINIRONIN library v2")
    if source.get("synthetic_included") is not True:
        raise RuntimeError("Unified corpus does not declare the approved synthetic auxiliary mix")
    input_path=Path(a.input)
    expected=source.get("train_jsonl_gz_sha256")
    if not expected or sha256_file(input_path)!=expected:
        raise RuntimeError("Unified corpus gzip SHA-256 does not match sources.json")

    roots=[str(x).replace("\\","/").rstrip("/") for x in library.get("roots",[])]
    exclusions=[re.compile(x,re.I) for x in library.get("exclude_path_patterns",[])]
    inclusions=[re.compile(x,re.I) for x in library.get("include_path_patterns",[])]
    if not roots:
        raise RuntimeError("Shareable library manifest has no roots")
    out=Path(a.out_dir); out.mkdir(parents=True,exist_ok=True)
    output=out/"train.jsonl.gz"
    counts=Counter()
    source_counts=Counter()
    domain_counts=Counter()
    synthetic_counts=Counter()
    file_counts=Counter()
    seen_rows=0
    with gzip.open(input_path,"rt",encoding="utf-8") as src, output.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw,mode="wb",mtime=0,compresslevel=1) as dst:
            for line_no,line in enumerate(src,1):
                if not line.strip():
                    counts["empty_lines"]+=1
                    continue
                seen_rows+=1
                try:
                    row=json.loads(line)
                except Exception as exc:
                    raise RuntimeError(f"Invalid JSON in unified corpus line {line_no}: {exc}") from exc
                if not isinstance(row,dict) or not isinstance(row.get("text"),str):
                    counts["invalid_rows"]+=1
                    continue
                path=str(row.get("source_id","")).replace("\\","/")
                if not path or not any(path==root or path.startswith(root+"/") for root in roots):
                    counts["outside_shareable_roots"]+=1
                    continue
                if any(rx.search(path) for rx in exclusions):
                    counts["rights_or_path_excluded"]+=1
                    continue
                if path.startswith("data/curated/") and inclusions and not any(rx.search(path) for rx in inclusions):
                    counts["curated_path_not_allowlisted"]+=1
                    continue
                if is_eval(row,path):
                    counts["evaluation_quarantined"]+=1
                    continue
                text=row["text"].strip()
                if not text:
                    counts["empty_text"]+=1
                    continue
                dst.write((json.dumps(row,ensure_ascii=False,separators=(",",":"),default=str)+"\n").encode("utf-8"))
                counts["accepted_records"]+=1
                file_counts[path]+=1
                source_counts[str(row.get("source") or row.get("dataset") or "unknown")]+=1
                domain_counts[str(row.get("domain") or "unclassified")]+=1
                synthetic_counts["synthetic" if row.get("synthetic") is True else "source_text"]+=1
    if counts["accepted_records"]==0:
        raise RuntimeError("Rights-filtered WISELUMEN export is empty")
    digest=sha256_file(output)
    result=dict(source)
    included_sources=[]
    for item in source.get("sources",[]):
        source_file=str(item.get("path",""))
        kept=int(file_counts.get(source_file,0))
        if kept:
            entry=dict(item)
            entry["records"]=kept
            entry["records_written"]=kept
            included_sources.append(entry)
    result.update({
        "schema":"minironin-wiselumen-shareable-export-v1",
        "sources":included_sources,
        "source_files":len(included_sources),
        "excluded_source_files":max(0,len(source.get("sources",[]))-len(included_sources)),
        "record_count":counts["accepted_records"],
        "records_seen_in_unified_artifact":seen_rows,
        "train_jsonl_gz_bytes":output.stat().st_size,
        "train_jsonl_gz_sha256":digest,
        "synthetic_included":True,
        "synthetic_and_source_counts":dict(synthetic_counts),
        "source_counts":dict(source_counts),
        "domain_counts":dict(domain_counts),
        "source_file_record_counts":dict(file_counts),
        "shareable_exclusion_counts":dict(counts),
        "library_artifact_id":"minironin-library-v2",
        "library_artifact_sha256":sha256_file(library_path),
        "rights_exclusion_patterns":library.get("exclude_path_patterns",[]),
        "rights_exclusions_applied":["Papers non-redistributable documents","TDX theses pending document-level rights","holdout/eval/test/validation/benchmark rows","paths outside the shareable library roots"],
        "unique_normalized_texts":"not_recomputed_after_rights_filter; exact duplicates removed during token-shard build",
    })
    quality={k:result.get(k) for k in (
        "record_count","records_seen_in_unified_artifact","synthetic_included",
        "synthetic_and_source_counts","source_counts","domain_counts",
        "shareable_exclusion_counts","library_artifact_id","library_artifact_sha256",
        "rights_exclusion_patterns","rights_exclusions_applied","unique_normalized_texts",
        "exclude_synthetic","quality_policy","volume_policy"
    )}
    (out/"sources.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    (out/"quality-report.json").write_text(json.dumps(quality,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    (out/"wiselumen-shareable-library-v1.json").write_text(json.dumps(library,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("WISELUMEN_SHAREABLE_EXPORT_READY",json.dumps({
        "records":counts["accepted_records"],"gzip_bytes":output.stat().st_size,
        "sha256":digest,"synthetic":dict(synthetic_counts),
        "excluded":dict(counts)
    },ensure_ascii=False,sort_keys=True),flush=True)

if __name__=="__main__":
    main()
