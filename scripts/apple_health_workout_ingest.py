#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Apple Health workout ingest via Health Auto Export (HAE) + iCloud.

Behavior:
  1. Scan the HAE app's iCloud container automation folder for
     HealthAutoExport-*.json.
  2. Defensively parse HAE's workouts array (schema variations tolerated).
  3. Use a dedupe ledger (.processed_workouts.json) to skip already-seen workouts.
  4. Append each new workout to a normalized Markdown log.
  5. Print new-workout summaries to stdout (for a cron announce). "NO_NEW" if none.

Files are never moved -- the HAE app owns the folder, so we leave it alone and
gate new workouts purely via the ledger.

Observed schema: {data:{workouts:[{name,start,end,duration,distance,
activeEnergyBurned(kJ),avgHeartRate,...}]}}. Some setups instead emit workouts
as .hae files under AutoSync/Workouts/ with Cocoa-epoch timestamps and kJ
energy -- both paths are handled.
"""
import json
import os
import re
import sys
import glob
import time
import subprocess
from datetime import datetime

# HAE writes into its own iCloud container Documents/<automation>/ folder
# (NOT CloudDocs). On macOS this is typically:
#   ~/Library/Mobile Documents/iCloud~com~ifunography~HealthExport/Documents
HAE_DOCS = os.environ.get("HAE_ICLOUD_DIR", "./data/hae")

OUT_DIR = os.environ.get("HEALTH_OUTPUT_DIR", "./data/output")
OUT_MD = os.path.join(OUT_DIR, "workouts.md")
LEDGER = os.path.join(OUT_DIR, ".processed_workouts.json")

# Workout .hae path (some HAE automations deliver workouts here rather than in
# the daily JSON).
HAE_WORKOUTS_DIR = os.path.join(HAE_DOCS, "AutoSync", "Workouts")
HAECAT = os.environ.get("HAECAT_BIN", "./haecat")
COCOA_EPOCH = 978307200  # 2001-01-01 -> unix offset

# Optional activity-name mapping (English key -> display label). Extend as needed.
ACTIVITY_LABELS = {
    "running": "running", "run": "running",
    "walking": "walking", "walk": "walking",
    "cycling": "cycling", "biking": "cycling",
    "hiking": "hiking",
    "functionalstrengthtraining": "strength", "traditionalstrengthtraining": "strength",
    "strengthtraining": "strength", "coretraining": "core",
    "highintensityintervaltraining": "HIIT", "hiit": "HIIT",
    "crosstraining": "crossfit", "crossfit": "crossfit",
    "elliptical": "elliptical", "rowing": "rowing", "swimming": "swimming",
    "yoga": "yoga", "pilates": "pilates",
    "mixedcardio": "mixed cardio", "cardio": "cardio",
}


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def find_workouts(obj):
    """Tolerate HAE schema variation: find the workouts array wherever it is."""
    if isinstance(obj, list):
        # A top-level array is assumed to be the workouts list.
        return obj
    if isinstance(obj, dict):
        for key in ("workouts", "Workouts"):
            if key in obj and isinstance(obj[key], list):
                return obj[key]
        if "data" in obj and isinstance(obj["data"], dict):
            return find_workouts(obj["data"])
    return []


def get(d, *keys):
    for k in keys:
        if isinstance(d, dict) and k in d and d[k] not in (None, ""):
            return d[k]
    return None


def qty(val, to_kcal=False):
    """{'qty':x,'units':'km'} or a number -> (value, unit). Optional kJ->kcal."""
    units = None
    num = None
    if isinstance(val, dict):
        num = val.get("qty", val.get("value"))
        units = val.get("units", val.get("unit"))
    elif isinstance(val, (int, float)):
        num = val
    if num is None:
        return None, None
    try:
        num = float(num)
    except (TypeError, ValueError):
        return None, None
    if to_kcal and units and units.lower() in ("kj", "kilojoule", "kilojoules"):
        num = num / 4.184
        units = "kcal"
    return num, units


def parse_dt(s):
    if not s:
        return None
    s = str(s).strip()
    fmts = [
        "%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S.%f %z",
    ]
    s2 = s.replace("Z", "+0000")
    # Normalize ISO colon timezone (+09:00).
    m = re.search(r"([+-]\d{2}):(\d{2})$", s2)
    if m:
        s2 = s2[: m.start()] + m.group(1) + m.group(2)
    for fmt in fmts:
        try:
            return datetime.strptime(s2, fmt)
        except ValueError:
            continue
    return None


def fmt_dur(seconds):
    if not seconds:
        return None
    seconds = int(round(float(seconds)))
    m, s = divmod(seconds, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def normalize(w):
    name_raw = get(w, "name", "type", "workoutActivityType") or "workout"
    key_name = re.sub(r"[^a-z]", "", str(name_raw).lower())
    label_name = ACTIVITY_LABELS.get(key_name, str(name_raw))

    start = parse_dt(get(w, "start", "startDate"))
    end = parse_dt(get(w, "end", "endDate"))
    date_str = start.strftime("%Y-%m-%d") if start else "?"
    label = start.strftime("%Y-%m-%d %H:%M") if start else date_str

    dur = get(w, "duration")
    if dur is None and start and end:
        dur = (end - start).total_seconds()
    dur_str = fmt_dur(dur)

    dist_num, dist_u = qty(get(w, "distance", "totalDistance", "distanceWalkingRunning"))
    en_num, en_u = qty(
        get(w, "activeEnergyBurned", "activeEnergy", "totalEnergyBurned", "activeEnergy_kcal"),
        to_kcal=True,
    )
    hr_num, _ = qty(get(w, "avgHeartRate", "averageHeartRate", "avgHeartRateBpm"))
    elev_num, _ = qty(get(w, "elevationAscended", "elevation", "elevationGain"))

    parts = []
    if dist_num is not None:
        u = dist_u or "km"
        parts.append(f"{dist_num:.2f}{u}")
    if dur_str:
        parts.append(dur_str)
    if en_num is not None:
        parts.append(f"{int(round(en_num))}kcal")

    extra = []
    if hr_num is not None:
        extra.append(f"avgHR {int(round(hr_num))}")
    if elev_num is not None:
        extra.append(f"ascent {int(round(elev_num))}m")

    # Dedupe key: start time (minute) + activity.
    dedup_start = start.strftime("%Y-%m-%dT%H:%M") if start else str(get(w, "start", "startDate"))
    dedup_key = f"{dedup_start}|{key_name}"

    line = f"{label} | {label_name}"
    if parts:
        line += " / " + " / ".join(parts)
    if extra:
        line += "  (" + ", ".join(extra) + ")"
    return dedup_key, date_str, line


def load_ledger():
    if os.path.exists(LEDGER):
        try:
            with open(LEDGER, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_ledger(s):
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    with open(LEDGER, "w", encoding="utf-8") as f:
        json.dump(sorted(s), f, ensure_ascii=False, indent=0)


def append_md(lines):
    os.makedirs(os.path.dirname(OUT_MD), exist_ok=True)
    header_needed = not os.path.exists(OUT_MD)
    with open(OUT_MD, "a", encoding="utf-8") as f:
        if header_needed:
            f.write("# Workout intake log (Health Auto Export -> iCloud -> auto collect)\n\n")
            f.write("Format: `date time | activity / distance / duration / kcal  (extra)`\n\n")
        for ln in lines:
            f.write(ln + "\n")


def cocoa_to_str(v):
    """Cocoa epoch (seconds since 2001-01-01) -> local time string (parse_dt format)."""
    try:
        return datetime.fromtimestamp(float(v) + COCOA_EPOCH).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return None


def decode_hae(path, tries=4):
    """haecat (LZFSE decoder) -> JSON. Re-download an iCloud placeholder and retry."""
    for i in range(tries):
        try:
            r = subprocess.run([HAECAT, path], timeout=30, capture_output=True)
            if r.returncode == 0 and r.stdout.strip():
                return json.loads(r.stdout.decode("utf-8"))
        except Exception:
            pass
        try:
            subprocess.run(["brctl", "download", path], timeout=30, capture_output=True)
        except Exception:
            pass
        time.sleep(1.5 * (i + 1))
    raise OSError(f"haecat decode failed: {os.path.basename(path)}")


def collect_hae_workouts(errors):
    """Decode AutoSync/Workouts/*.hae into workout dicts.
    Observed schema: {activeEnergy(kJ number), start/end(Cocoa epoch seconds),
    duration(seconds), totalDistance(km), name, METs, ...} -- no avgHeartRate.
    Convert start/end to strings and activeEnergy to a qty dict so normalize()
    consumes it unchanged."""
    if not os.path.isdir(HAE_WORKOUTS_DIR) or not os.path.exists(HAECAT):
        return []
    paths = sorted(glob.glob(os.path.join(HAE_WORKOUTS_DIR, "*.hae")))
    try_download(paths)
    out = []
    for p in paths:
        try:
            data = decode_hae(p)
        except Exception as e:
            errors.append(f"{os.path.basename(p)}: {e}")
            continue
        items = data if isinstance(data, list) else [data]
        for w in items:
            if not isinstance(w, dict):
                continue
            w = dict(w)
            for k in ("start", "end"):
                if isinstance(w.get(k), (int, float)):
                    s = cocoa_to_str(w[k])
                    if s:
                        w[k] = s
            if isinstance(w.get("activeEnergy"), (int, float)):
                w["activeEnergyBurned"] = {"qty": w["activeEnergy"], "units": "kJ"}
            if isinstance(w.get("totalDistance"), (int, float)):
                w["distance"] = {"qty": w["totalDistance"], "units": "km"}
            out.append(w)
    return out


SESSION_GAP_MIN = 15   # exercise-minute datapoints farther apart than this -> separate session
SESSION_MIN_DUR = 20   # sessions shorter than this are treated as incidental activity and ignored


def collect_json_metric_workouts(files, covered_dates, errors):
    """Reconstruct real workout sessions from the daily JSON metrics.
    Some watch workouts arrive only as metric datapoints (not as workouts[] or
    .hae); looking at running_speed alone would shrink a walk+run session to
    only the fast-run portion. Use Apple's official apple_exercise_time as the
    session definition: cluster its per-minute datapoints by a 15-minute gap,
    then sum distance/active energy and average heart rate within the window.
    running_speed in the window -> running, else generic 'workout'."""
    out = []
    for fpath in files:
        try:
            data = load_json_resilient(fpath)
        except Exception as e:
            errors.append(f"{os.path.basename(fpath)}: metric parse failed {e}")
            continue
        ms = data.get("data", {}).get("metrics", []) if isinstance(data, dict) else []
        mm = {m.get("name"): m.get("data", []) for m in ms if isinstance(m, dict)}
        aet = sorted(d for d in
                     (parse_dt(dp.get("date")) for dp in mm.get("apple_exercise_time", [])
                      if isinstance(dp, dict)) if d)
        if not aet:
            continue

        # 15-minute-gap clustering.
        sessions, cur = [], [aet[0]]
        for t in aet[1:]:
            if (t - cur[-1]).total_seconds() <= SESSION_GAP_MIN * 60:
                cur.append(t)
            else:
                sessions.append(cur)
                cur = [t]
        sessions.append(cur)

        for sess in sessions:
            start, end = sess[0], sess[-1]
            if start.strftime("%Y-%m-%d") in covered_dates:
                continue  # a workout object already exists that day -> skip (dedupe)
            if (end - start).total_seconds() < SESSION_MIN_DUR * 60:
                continue

            def in_win(dp):
                d = parse_dt(dp.get("date")) if isinstance(dp, dict) else None
                return bool(d and start <= d <= end)

            def sum_in(name):
                return sum(float(dp["qty"]) for dp in mm.get(name, [])
                           if in_win(dp) and isinstance(dp.get("qty"), (int, float)))

            def avg_in(name):
                vals = [float(dp["qty"]) for dp in mm.get(name, [])
                        if in_win(dp) and isinstance(dp.get("qty"), (int, float))]
                return sum(vals) / len(vals) if vals else None

            is_run = any(in_win(dp) for dp in mm.get("running_speed", []))
            w = {
                "name": "running" if is_run else "workout",
                "start": start.strftime("%Y-%m-%d %H:%M:%S %z").strip(),
                "end": end.strftime("%Y-%m-%d %H:%M:%S %z").strip(),
                "distance": {"qty": sum_in("walking_running_distance"), "units": "km"},
                "activeEnergyBurned": {"qty": sum_in("active_energy"), "units": "kJ"},
            }
            hr = avg_in("heart_rate")
            if hr is not None:
                w["avgHeartRate"] = hr
            out.append(w)
    return out


def collect_files():
    """Gather export JSONs from the HAE container automation folders.
    The glob excludes config files like Automations/manifest and tolerates
    folder-name normalization variants."""
    pat = os.path.join(HAE_DOCS, "*", "HealthAutoExport-*.json")
    return sorted(glob.glob(pat))


def try_download(paths):
    """Pre-download iCloud dataless placeholders to avoid read failures (best-effort)."""
    for p in paths:
        try:
            subprocess.run(["brctl", "download", p], timeout=30, capture_output=True)
        except Exception:
            pass


def load_json_resilient(path, tries=4):
    """An iCloud placeholder can raise EDEADLK because bytes arrive late even
    after brctl download returns. Re-download that one file and retry."""
    import time
    last = None
    for i in range(tries):
        try:
            return load_json(path)
        except OSError as e:
            last = e
            try:
                subprocess.run(["brctl", "download", path], timeout=30, capture_output=True)
            except Exception:
                pass
            time.sleep(1.5 * (i + 1))
    raise last


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    if not os.path.isdir(HAE_DOCS):
        print("NO_NEW")
        return
    files = collect_files()
    try_download(files)

    ledger = load_ledger()
    # Cross-source dedupe: the daily JSON may use localized activity names
    # (empty keyname) while .hae uses English, so the same workout gets a
    # different key -> also block by start-time (minute) prefix.
    seen_starts = {k.split("|")[0] for k in ledger}
    new_lines = []
    errors = []

    # 1) Collect workout objects (workouts[] + .hae) first -- these are canonical.
    object_workouts = []
    for fpath in files:
        try:
            data = load_json_resilient(fpath)
        except Exception as e:
            errors.append(f"{os.path.basename(fpath)}: parse failed {e}")
            continue
        object_workouts.extend(w for w in find_workouts(data) if isinstance(w, dict))
    object_workouts.extend(collect_hae_workouts(errors))

    # Dates that already have a workout record -> skip metric reconstruction that
    # day (avoid duplicate backfill). Use ledger dates because .hae source files
    # may be pruned after some days; add this run's newly found object dates too.
    covered_dates = {k[:10] for k in ledger if len(k) >= 10}
    for w in object_workouts:
        s = parse_dt(get(w, "start", "startDate"))
        if s:
            covered_dates.add(s.strftime("%Y-%m-%d"))

    # 2) Only reconstruct sessions from metrics for days without a workout object.
    all_workouts = object_workouts + collect_json_metric_workouts(files, covered_dates, errors)

    for w in all_workouts:
        key, _date, line = normalize(w)
        start_min = key.split("|")[0]
        if key in ledger or start_min in seen_starts:
            continue
        ledger.add(key)
        seen_starts.add(start_min)
        new_lines.append(line)

    if new_lines:
        append_md(new_lines)
        save_ledger(ledger)

    if errors:
        for e in errors:
            print("ERR " + e, file=sys.stderr)

    if new_lines:
        print("NEW_WORKOUTS " + str(len(new_lines)))
        for ln in new_lines:
            print(ln)
    else:
        print("NO_NEW")


if __name__ == "__main__":
    main()
