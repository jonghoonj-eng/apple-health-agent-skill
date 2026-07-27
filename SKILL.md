---
name: apple-health-agent
description: >
  Collect Apple Health (iPhone) data onto your own always-on Mac and let your AI
  agent (OpenClaw / Claude Code) report a daily health briefing. Covers the Health
  Auto Export → iCloud → pull pipeline, a Swift LZFSE decoder for .hae files,
  sleep/weight/workout parsers, and a daily-briefing cron. Use when the user runs
  a personal agent on a Mac and wants their iPhone/Apple Health numbers pulled in
  automatically.
---

# Apple Health → Agent (iPhone)

Self-hosted collection of Apple Health data for people already running a personal
AI agent (OpenClaw or Claude Code) on an always-on Mac. The iPhone exports via
Health Auto Export to iCloud; the Mac **pulls** and parses; the agent reports.

**This skill contains code and methodology only. No personal data.**

## When to use this skill

Trigger when the user:
- has an **iPhone / Apple Health** and an always-on Mac running your agent,
- wants sleep / weight / workouts collected automatically,
- asks for a daily health briefing from that data.

(Galaxy / Samsung Health users: use the companion `samsung-health-agent` skill.)

## Architecture (pull model)

```
[iPhone]                    [iCloud Drive]            [Mac running your agent]
Apple Health
   │
   ▼
Health Auto Export app
   │ AutoSync (daily, automatic)
   ▼
 .hae (LZFSE)  ──▶  app iCloud container  ──▶  haecat (Swift LZFSE decoder)
 or JSON fallback                               │
                                                ▼
                                  apple_health_metrics_ingest.py (sleep/weight)
                                  apple_health_workout_ingest.py (workouts)
                                                │
                                                ▼
                                  apple_metrics.md / workouts.md ──▶ daily briefing
```

- **Pull model**: HAE uploads to iCloud; the Mac reads those files. No inbound
  server exposure needed.
- `.hae` is **LZFSE-compressed** (not gzip). Decode natively with macOS
  `Compression.framework` via `haecat.swift`.

## Setup: help the user do these steps

Walk the user through it one step at a time. Do NOT assume anything is done.

1. **iPhone app**: Health Auto Export — JSON+CSV (HAE). Premium is **$6.99/yr or
   $24.99 lifetime** (AutoSync needs Premium).
2. **Grant HAE** read access to the Apple Health data types wanted (Sleep,
   Weight, Workouts).
3. **Enable AutoSync** in HAE to write daily to its iCloud container. Turn on
   iCloud Drive on both iPhone and Mac for the same Apple ID.
4. **Build the decoder** on the Mac (needs Xcode command line tools):
   `swiftc -O scripts/haecat.swift -o haecat`, then point `HAECAT_BIN` at it.
5. **`.env`**: `cp .env.example .env`. Set `HAE_ICLOUD_DIR` to the HAE app's
   iCloud "Documents" folder (typically
   `$HOME/Library/Mobile Documents/iCloud~com~ifunography~HealthExport/Documents`).
6. **Run parsers** on a schedule (cron/launchd).
7. **Verify**: run the parsers, confirm `apple_metrics.md` / `workouts.md` fill in.

## Running the parsers

```bash
swiftc -O scripts/haecat.swift -o haecat          # once, macOS only
python3 scripts/apple_health_metrics_ingest.py    # sleep + weight
python3 scripts/apple_health_workout_ingest.py    # workouts
# or:
sh scripts/ingest_workouts.sh                     # iCloud force-download + run
```
Parsers are idempotent/ledgered; safe to re-run from cron.

## Daily briefing cron

Register a once-a-day job that runs the parsers then reports the latest day.

**OpenClaw** (`cron` tool): an isolated agentTurn job, e.g. 21:00 daily, that runs
the two parsers and reads the last day of `apple_metrics.md` / `workouts.md`,
then reports sleep/weight/workouts. Reply `NO_REPLY` when nothing new so it stays
silent. (OpenClaw cron gotchas: after editing an agentTurn payload run `cron edit
<id> --clear-tools`; payload patches are full replacements.)

**Claude Code** (external scheduler): a daily launchd/cron that runs the parsers
and pipes the latest day into a Claude prompt for the briefing.

Single daily run — no polling loops. Do not nag about missing data (a wearable
not worn = legitimately no data, not an error). Large manual re-exports queue in
the HAE app and trickle up over hours — that's normal, don't re-trigger.

## Privacy rules (enforce these)

- Never place real health values, secrets, or `.hae`/output files in the repo.
  All are `.gitignore`d; keep it that way.
- Env vars carry all paths — nothing hardcoded.
