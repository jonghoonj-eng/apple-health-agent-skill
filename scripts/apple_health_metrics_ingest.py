#!/usr/bin/env python3
"""Apple Health metrics (sleep + weight) ingest via Health Auto Export (HAE).

The Health Auto Export app's AutoSync feature writes Apple Health metrics into
per-metric folders as LZFSE-compressed .hae files, once per day (no iOS
Shortcut needed; syncs anywhere including over cellular). Files land in the
app's own iCloud container:

  <HAE_ICLOUD_DIR>/AutoSync/HealthMetrics/
      sleep_analysis/YYYYMMDD.hae
      weight_body_mass/YYYYMMDD.hae

This script:
  1) decodes .hae via `haecat` (a tiny Swift Compression.framework LZFSE
     decoder) and parses the JSON,
  2) computes per-day actual sleep (core/rem/deep/awake breakdown) + weight (kg),
  3) regenerates a Markdown summary from source on every run (idempotent -- if
     the day's sleep updates later, the newest value is reflected).

Fallback: some HAE app/automation configurations stop producing AutoSync .hae
files for a metric. As a backup source, the daily-export JSON
(<container>/<automation>/HealthAutoExport-*.json) metrics[sleep_analysis,
weight_body_mass] are also read -- .hae wins, JSON fills only missing dates.

Time is Apple/Cocoa epoch (2001-01-01); the canonical display date is the
filename date (YYYYMMDD).
"""
import os
import sys
import glob
import json
import subprocess
from datetime import datetime, timedelta

# HAE's iCloud container. On macOS this is typically:
#   ~/Library/Mobile Documents/iCloud~com~ifunography~HealthExport/Documents
# Set it via env so no personal path is hardcoded.
HAE_ICLOUD_DIR = os.environ.get("HAE_ICLOUD_DIR", "./data/hae")
HAE_METRICS = os.path.join(HAE_ICLOUD_DIR, "AutoSync", "HealthMetrics")

# Path to the compiled `haecat` LZFSE decoder (see haecat.swift).
HAECAT = os.environ.get("HAECAT_BIN", "./haecat")

OUT_DIR = os.environ.get("HEALTH_OUTPUT_DIR", "./data/output")
OUT_MD = os.path.join(OUT_DIR, "apple_metrics.md")

DAYS_BACK = int(os.environ.get("HEALTH_DAYS_BACK", "21"))
WARN_MD = os.path.join(OUT_DIR, ".pipeline_warnings.md")
PIPELINE_WARNINGS = []  # raw had a value but it didn't reach the output (self-check)


def hae_files(metric_dir):
    d = os.path.join(HAE_METRICS, metric_dir)
    if not os.path.isdir(d):
        return []
    return sorted(glob.glob(os.path.join(d, "*.hae")))


def icloud_download(path):
    """Best-effort materialize of an iCloud dataless placeholder (macOS only).
    Harmless no-op if `brctl` is unavailable."""
    try:
        subprocess.run(["brctl", "download", path], timeout=30, capture_output=True)
    except Exception:
        pass


def decode(path, tries=4):
    """Decode a .hae to a JSON dict via haecat.
    An iCloud placeholder can return from `brctl download` before its bytes
    actually arrive, so decode may come back empty -> re-download and retry."""
    import time
    for i in range(tries):
        icloud_download(path)
        try:
            out = subprocess.run([HAECAT, path], timeout=30, capture_output=True).stdout
        except Exception:
            out = b""
        if out:
            try:
                return json.loads(out.decode("utf-8", "replace"))
            except Exception:
                pass
        time.sleep(1.0 * (i + 1))
    return None


def date_from_name(path):
    """Filename YYYYMMDD.hae / 'YYYYMMDD N.hae' (iCloud conflict copy) -> 'YYYY-MM-DD'."""
    base = os.path.basename(path)
    stem = base.split(".")[0]
    digits = stem.split(" ")[0]  # drop iCloud conflict suffixes like " 2"
    if len(digits) == 8 and digits.isdigit():
        return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}"
    return stem


def fmt_hm(hours):
    total_min = int(round(hours * 60))
    h, m = divmod(total_min, 60)
    if h and m:
        return f"{h}h{m}m"
    if h:
        return f"{h}h"
    return f"{m}m"


def parse_sleep(data):
    """Sum sleep segments -> dict(total, core, deep, rem, awake) in hours."""
    segs = data.get("data") if isinstance(data, dict) else None
    if not isinstance(segs, list):
        return None
    core = deep = rem = awake = total = 0.0
    for s in segs:
        if not isinstance(s, dict):
            continue
        core += float(s.get("core", 0) or 0)
        deep += float(s.get("deep", 0) or 0)
        rem += float(s.get("rem", 0) or 0)
        awake += float(s.get("awake", 0) or 0)
        total += float(s.get("totalSleep", 0) or 0)
    # If totalSleep is empty, fall back to core+rem+deep.
    if total <= 0:
        total = core + deep + rem
    if total <= 0 and awake <= 0:
        return None
    return {"total": total, "core": core, "deep": deep, "rem": rem, "awake": awake}


def parse_weight(data):
    """Return kg weight (latest measurement) or None."""
    entries = data.get("data") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return None
    best = None  # (start, qty)
    for e in entries:
        if not isinstance(e, dict):
            continue
        if str(e.get("unit", "")).lower() != "kg":
            continue
        qty = e.get("qty")
        if qty is None:
            continue
        st = e.get("start", 0) or 0
        if best is None or st >= best[0]:
            best = (st, float(qty))
    if best is None:
        return None
    return best[1]


def source_name(data):
    try:
        for e in data.get("data", []):
            srcs = e.get("sources")
            if isinstance(srcs, list) and srcs:
                nm = srcs[0].get("name")
                if nm:
                    return nm
    except Exception:
        pass
    return None


def collect():
    """Build date -> {sleep, weight, wsrc}."""
    cutoff = datetime.now() - timedelta(days=DAYS_BACK)
    rows = {}

    for path in hae_files("sleep_analysis"):
        d = date_from_name(path)
        try:
            if datetime.strptime(d, "%Y-%m-%d") < cutoff:
                continue
        except Exception:
            pass
        data = decode(path)
        if not data:
            continue
        sl = parse_sleep(data)
        if sl:
            rows.setdefault(d, {})["sleep"] = sl

    for path in hae_files("weight_body_mass"):
        d = date_from_name(path)
        try:
            if datetime.strptime(d, "%Y-%m-%d") < cutoff:
                continue
        except Exception:
            pass
        data = decode(path)
        if not data:
            continue
        w = parse_weight(data)
        if w is not None:
            rows.setdefault(d, {})["weight"] = w
            src = source_name(data)
            if src:
                rows[d]["wsrc"] = src

    collect_json_fallback(rows, cutoff)
    return rows


def collect_json_fallback(rows, cutoff):
    """Fill dates missing from .hae using the daily-export JSON."""
    docs = HAE_ICLOUD_DIR
    for path in sorted(glob.glob(os.path.join(docs, "*", "HealthAutoExport-*.json"))):
        stem = os.path.basename(path)[len("HealthAutoExport-"):-len(".json")]
        try:
            if datetime.strptime(stem, "%Y-%m-%d") < cutoff:
                continue
        except Exception:
            continue
        icloud_download(path)
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except Exception:
            continue
        for metric in doc.get("data", {}).get("metrics", []):
            name = metric.get("name")
            for dp in metric.get("data", []):
                if not isinstance(dp, dict):
                    continue
                d = str(dp.get("date", ""))[:10]
                if len(d) != 10:
                    continue
                if name == "sleep_analysis" and "sleep" not in rows.get(d, {}):
                    sl = parse_sleep({"data": [dp]})
                    if sl:
                        rows.setdefault(d, {})["sleep"] = sl
                    else:
                        PIPELINE_WARNINGS.append(
                            f"{d} sleep_analysis: datapoint present but parsed to 0 (raw={dp})"
                        )
                elif name == "weight_body_mass" and "weight" not in rows.get(d, {}):
                    qty = dp.get("qty")
                    unit = str(metric.get("units") or dp.get("units") or dp.get("unit") or "").lower()
                    if qty is not None and unit == "kg":
                        rows.setdefault(d, {})["weight"] = float(qty)
                    else:
                        PIPELINE_WARNINGS.append(
                            f"{d} weight_body_mass: raw qty={qty!r} not reflected (unit={unit!r})"
                        )


def render(rows):
    lines = [
        "# Apple Health metrics intake (HAE AutoSync -> LZFSE decode -> auto collect)",
        "",
        "Regenerated from source on every run (idempotent).",
        "",
    ]
    for d in sorted(rows.keys(), reverse=True):
        r = rows[d]
        parts = []
        sl = r.get("sleep")
        if sl:
            detail = (
                f"deep {fmt_hm(sl['deep'])} / rem {fmt_hm(sl['rem'])} / "
                f"core {fmt_hm(sl['core'])} / awake {fmt_hm(sl['awake'])}"
            )
            parts.append(f"sleep {fmt_hm(sl['total'])} ({detail})")
        if "weight" in r:
            src = f" ({r['wsrc']})" if r.get("wsrc") else ""
            parts.append(f"weight {r['weight']:.1f}kg{src}")
        if parts:
            lines.append(f"{d} | " + " | ".join(parts))
    lines.append("")
    return "\n".join(lines)


def write_warnings():
    """Write PIPELINE_WARNINGS to WARN_MD (if any) / remove it (if none).
    Surfaces cases where the source had a value that never reached the output."""
    if PIPELINE_WARNINGS:
        lines = [
            "# Apple Health pipeline self-check warnings (auto-generated)",
            "",
            "Below: values present in the raw JSON that did NOT reach the final output.",
            "Possible parser bug (e.g. unit field in an unexpected place).",
            "",
        ]
        lines += [f"- {w}" for w in PIPELINE_WARNINGS]
        lines.append("")
        os.makedirs(os.path.dirname(WARN_MD), exist_ok=True)
        with open(WARN_MD, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        print(f"WARN {len(PIPELINE_WARNINGS)} item(s) -- see {WARN_MD}", file=sys.stderr)
        for w in PIPELINE_WARNINGS:
            print(f"WARN {w}", file=sys.stderr)
    elif os.path.exists(WARN_MD):
        os.remove(WARN_MD)


def main():
    if not os.path.isdir(HAE_METRICS):
        print("NO_DATA")
        return
    if not os.path.exists(HAECAT):
        print("ERR haecat not found -- swiftc -O haecat.swift -o haecat", file=sys.stderr)
        print("NO_DATA")
        return
    rows = collect()
    write_warnings()
    if not rows:
        print("NO_DATA")
        return
    os.makedirs(os.path.dirname(OUT_MD), exist_ok=True)
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write(render(rows))
    print("OK " + str(len(rows)) + "days")
    for d in sorted(rows.keys(), reverse=True)[:2]:
        r = rows[d]
        s = r.get("sleep")
        st = fmt_hm(s["total"]) if s else "-"
        w = f"{r['weight']:.1f}kg" if "weight" in r else "-"
        print(f"{d}: sleep {st} / weight {w}")
    if PIPELINE_WARNINGS:
        print(f"PIPELINE_WARNINGS {len(PIPELINE_WARNINGS)} item(s) -- see {WARN_MD}")


if __name__ == "__main__":
    main()
