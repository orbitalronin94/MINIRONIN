#!/usr/bin/env python3
"""Read-only audit of the frozen master corpus for legacy model instructions and evaluation leakage."""
import csv, io, json, re, sys, zipfile
from pathlib import PurePosixPath

MASTER = "master-package.zip"
OUT = "audit-report"
TEXT_EXT = {".jsonl",".json",".txt",".md",".csv",".tsv",".yaml",".yml",".xml",".html",".rst"}
LEGACY = [
    ("minironin_identity", re.compile(r"\b(?:eres|soy|you are|i am)\s+(?:el\s+)?minironin\b", re.I)),
    ("lumen_identity", re.compile(r"\b(?:eres|soy|you are|i am)\s+(?:el\s+)?lumen\b", re.I)),
    ("roninia_identity", re.compile(r"\b(?:eres|soy|you are|i am)\s+(?:el\s+)?roninia\b", re.I)),
    ("dense_10m_architecture", re.compile(r"(?:9[.,]974[.,]288|10\s*(?:m|millones?)\s*(?:de\s*)?par[aá]metros|10m\s+parameters|dense.{0,30}10m)", re.I)),
    ("old_architecture_instruction", re.compile(r"(?:system\s*prompt|system_prompt|instrucci[oó]n(?:es)?\s+del\s+sistema).{0,100}(?:minironin|roninia|lumen|10m|100m)", re.I)),
    ("model_specific_instruction", re.compile(r"(?:modelo|model|checkpoint|tokenizer|tokenizador).{0,100}(?:minironin|roninia|lumen|wise-ronin|heretic-ronin)", re.I)),
]
SPLIT = re.compile(r"(^|[/_.-])(holdout|eval(?:uation)?|test|benchmark|validation|valid|dev)([/_.-]|$)", re.I)
def flatten(obj):
    if isinstance(obj, str): yield obj
    elif isinstance(obj, dict):
        for v in obj.values(): yield from flatten(v)
    elif isinstance(obj, list):
        for v in obj: yield from flatten(v)
def decode_line(raw):
    try: return raw.decode("utf-8")
    except UnicodeDecodeError: return ""
def scan_member(zf, member, outer_name, report, counts):
    path = member.filename
    suffix = PurePosixPath(path).suffix.lower()
    counts["files_seen"] += 1
    if SPLIT.search(path):
        counts["quarantine_files"] += 1
    if suffix not in TEXT_EXT or member.file_size > 512*1024*1024:
        return
    try:
        with zf.open(member) as f:
            line_no = 0
            for raw in f:
                line_no += 1
                text = decode_line(raw)
                if not text.strip(): continue
                counts["text_lines"] += 1
                candidate = text
                if suffix in {".jsonl",".json"}:
                    try:
                        obj = json.loads(text)
                        candidate = " ".join(flatten(obj))
                    except Exception:
                        pass
                for label, pattern in LEGACY:
                    if pattern.search(candidate):
                        counts["legacy_hits"] += 1
                        report.writerow([outer_name,path,line_no,label,candidate[:700].replace("\n"," ")])
                if line_no % 1000000 == 0:
                    print(f"AUDIT_PROGRESS archive={outer_name} file={path} lines={line_no}", flush=True)
    except Exception as e:
        counts["read_errors"] += 1
        report.writerow([outer_name,path,0,"READ_ERROR",str(e)[:700]])
def main():
    import os
    os.makedirs(OUT,exist_ok=True)
    counts={"files_seen":0,"text_lines":0,"legacy_hits":0,"quarantine_files":0,"read_errors":0}
    hits_path=f"{OUT}/legacy-model-candidates.csv"
    with zipfile.ZipFile(MASTER) as outer, open(hits_path,"w",newline="",encoding="utf-8") as hf:
        w=csv.writer(hf); w.writerow(["package","path","line","candidate_type","sample"])
        nested=[i for i in outer.infolist() if i.filename.lower().endswith(".zip")]
        if not nested: raise RuntimeError("Master artifact contains no nested ZIP archives")
        for item in nested:
            print(f"AUDIT_ARCHIVE_START {item.filename} bytes={item.file_size}",flush=True)
            with outer.open(item) as nested_stream:
                data=io.BytesIO(nested_stream.read())
            with zipfile.ZipFile(data) as zf:
                for member in zf.infolist():
                    if not member.is_dir(): scan_member(zf,member,item.filename,w,counts)
            print(f"AUDIT_ARCHIVE_DONE {item.filename}",flush=True)
    counts["candidate_rows_csv"]=hits_path
    counts["policy"]="Read-only heuristic scan; candidate hits require semantic review; historical mentions are not auto-rewritten."
    with open(f"{OUT}/summary.json","w",encoding="utf-8") as f: json.dump(counts,f,ensure_ascii=False,indent=2)
    print("CORPUS_AUDIT_RESULT "+json.dumps(counts,ensure_ascii=False,sort_keys=True),flush=True)
if __name__=="__main__": main()
