# apple-health-agent-skill

**아이폰 애플헬스** 데이터를 클라우드 벤더 없이 **내 맥(상시가동)** 으로 자동 수집하고,
내가 운영하는 AI 에이전트(OpenClaw / Claude Code)가 **매일 건강 브리핑**을 하게 만드는 스킬.
아이폰은 한 번만 설정하면 그 뒤로는 손대지 않아도 된다.

이 저장소는 **방법론과 재사용 가능한 코드**만 담는다. 개인 데이터는 일절 포함하지 않는다.

> **핵심 = HAE의 `.hae`(Apple LZFSE) 잠금해제.** HAE가 iCloud로 내보내는 `.hae`는 gzip이 아니라 Apple LZFSE 블록 포맷이라 표준 도구로 못 푼다 — 대부분 여기서 막힌다. 이 스킬은 macOS `Compression.framework` 네이티브 디코더(`haecat.swift`)로 그걸 열어 파싱·정규화해 **에이전트에 물려주는** 유일한 경로다. 게다가 **상용화 검증된 1회성 구입 상용앱 하나**(HAE 평생 $24.99, 약 3.4만원)만으로 굴러가는 얇은 스킬이고, 데이터를 미리 정규화 텍스트로 뽑아둬 브리핑 때 대용량 원본을 안 읽어 **토큰이 절약**된다 = **토큰절감 데일리 건강브리핑 루틴 셋업 스킬**.

> 대상: 이미 맥에서 OpenClaw 에이전트나 Claude Code를 운영하는 **아이폰 애플헬스 유저**.
> 갤럭시폰/삼성헬스는 짝 저장소 `samsung-health-agent-skill`을 쓴다.

> English section below. / 영문 설명은 아래에.

---

## 왜 만들었나 (Motivation)

- 건강 데이터를 **한곳에 자동으로** 모으고 싶었다 — 매일 앱을 열어 캡처하거나 수동 내보내기를 하지 않고.
- 데이터의 **소유권을 내 맥에** 두고 싶었다. 3rd-party 헬스 서비스에 업로드하지 않는다.
- 수집한 데이터를 이미 돌리는 에이전트가 **매일 브리핑**하게 한다.

## 필요한 것 (Requirements)

| 항목 | 비고 |
|------|------|
| 아이폰 + 애플헬스 | |
| Health Auto Export (HAE) 앱 | Premium **$6.99/년 또는 $24.99 평생**(AutoSync는 Premium 필요) |
| iCloud Drive | 아이폰·맥 동일 Apple ID |
| 상시가동 맥 | 에이전트 실행 + `haecat` 빌드용 Xcode CLT |

## 전체 구조 (Architecture) — 풀 모델

```
[아이폰]                     [iCloud Drive]           [맥 (에이전트 실행)]
Apple Health
   │
   ▼
Health Auto Export 앱
   │ AutoSync (일 단위 자동)
   ▼
 .hae (LZFSE 압축)  ──▶  앱 iCloud 컨테이너  ──▶  haecat (Swift LZFSE 디코더)
 또는 JSON 폴백                                     │
                                                   ▼
                                    apple_health_metrics_ingest.py (수면·체중)
                                    apple_health_workout_ingest.py (운동)
                                                   │
                                                   ▼
                                    apple_metrics.md / workouts.md ──▶ 일일 브리핑
```

- **풀 모델**: HAE 앱이 iCloud로 올린 파일을 맥이 읽어간다. 별도 서버 노출이 필요 없다.
- `.hae`는 **LZFSE 압축**(gzip 아님). macOS `Compression.framework`로 네이티브 디코드(`haecat.swift`).

## 설계 트레이드오프 & 함정 (진짜 쓸모 있는 부분)

- **`.hae`는 LZFSE 다 (gzip 아님).** HAE가 쓰는 `.hae` 확장자는 Apple LZFSE 블록 포맷(`bvx…` 매직)이다. 표준 gzip/zlib 도구로 못 푼다. macOS `Compression.framework`의 `COMPRESSION_LZFSE`로 디코드한다 — `haecat.swift` 참고.
- **Cocoa epoch 오프셋 (`+978307200`).** 애플헬스 타임스탬프는 2001-01-01 기준(Cocoa/NSDate epoch)이다. Unix epoch로 바꾸려면 `+978307200`초를 더한다.
- **멱등 · 원장(ledger) 중복 제거.** 운동은 append형이라 dedupe 원장으로 이미 처리한 운동을 건너뛴다. 교차 소스(한글 종목명 JSON vs 영문 종목명 `.hae`)는 **시작시각(분) prefix**로도 중복 차단.
- **iCloud dataless placeholder.** iCloud 파일은 실제 바이트가 로컬에 없는 "placeholder"일 수 있다. `brctl download` 후에도 바이트가 늦게 도착해 읽기가 실패(EDEADLK)하기도 한다 → 재다운로드 + 짧은 대기 후 재시도로 방어한다.
- **자가검증 경고.** 원본엔 값이 있는데 파싱 결과에 안 실린 경우를 조용히 흘리지 않고 `*_warnings.md`에 남긴다. 파서 스키마 오인을 빨리 잡기 위한 안전장치.
- **대량 재내보내기 지연은 정상.** 여러 날짜분을 한 번에 재내보내면 HAE 앱의 백그라운드 큐가 몇 시간에 걸쳐 순차 업로드한다 — 재실행·재진단 불필요, 앱을 열어두면 flush가 빨라진다.

## 구성 요소 (Files)

| 파일 | 역할 |
|------|------|
| `scripts/apple_health_metrics_ingest.py` | HAE 수면·체중 (`.hae` LZFSE + JSON 폴백) 파서 |
| `scripts/apple_health_workout_ingest.py` | HAE 운동 파서 (JSON `workouts[]` · `.hae` · metric 재구성) |
| `scripts/haecat.swift` | `.hae`(LZFSE) → JSON 디코더 (`swiftc -O`) |
| `scripts/ingest_workouts.sh` | iCloud 강제 다운로드 후 운동 파서 실행 래퍼 |
| `SKILL.md` | 에이전트용 지시서 (설정 안내 · 크론 등록) |

## 시작하기 (Quick start)

```bash
cp .env.example .env                          # HAE_ICLOUD_DIR, HAECAT_BIN 등 채우기
swiftc -O scripts/haecat.swift -o haecat      # macOS 필요 (Compression.framework)

# 파서 (크론 등으로 주기 실행)
python3 scripts/apple_health_metrics_ingest.py
python3 scripts/apple_health_workout_ingest.py
```

모든 경로는 환경변수로 주입된다. 전체 목록은 `.env.example`.

## 사생활 · 보안 (Privacy & Security)

- 이 저장소에는 **어떤 개인 건강 수치·식별자도 없다.** 코드만 있다.
- 실제 데이터(`*.hae`, 출력 `*.json/*.md`), 시크릿(`.env`)은 `.gitignore`로 제외된다.

---

## English

**apple-health-agent-skill** — collect your **iPhone / Apple Health** data onto
**your own always-on Mac** (no cloud vendor), and let the AI agent you already
run (OpenClaw / Claude Code) deliver a **daily health briefing**. Set up the
iPhone once; it then runs unattended. Code and methodology only — no personal
data. (Galaxy/Samsung Health users: see the companion `samsung-health-agent-skill`.)

**The core: unlocking HAE's `.hae` (Apple LZFSE).** The `.hae` files HAE exports
to iCloud aren't gzip — they're Apple's LZFSE block format that standard tools
can't open, which is where most people get stuck. This skill decodes them
natively via macOS `Compression.framework` (`haecat.swift`), then parses and
normalizes them to feed **your agent**. It stays light too — a single
**commercially-proven, one-time-purchase app** (HAE $24.99 lifetime) — and
pre-normalizes data to text so the daily briefing reads a compact summary, not
bulky raw payloads (**token-saving daily-health-briefing routine setup skill**).

### Requirements
iPhone + Apple Health; **Health Auto Export** app (Premium $6.99/yr or $24.99
lifetime, needed for AutoSync); iCloud Drive on the same Apple ID; an always-on
Mac running your agent (plus Xcode CLT to build `haecat`).

### Pipeline (pull)
Apple Health → Health Auto Export app → iCloud Drive (`.hae` LZFSE, JSON
fallback) → `haecat` Swift LZFSE decoder → `apple_health_metrics_ingest.py`
(sleep/weight) + `apple_health_workout_ingest.py` (workouts) →
`apple_metrics.md` / `workouts.md`.

### Gotchas worth knowing
- **`.hae` is LZFSE, not gzip.** Apple's LZFSE block format (`bvx…` magic).
  Decode with macOS `Compression.framework` (`COMPRESSION_LZFSE`) — see
  `haecat.swift`.
- **Cocoa epoch offset (`+978307200`).** Apple Health timestamps are seconds
  since 2001-01-01; add `978307200` to get Unix time.
- **Idempotent ledger to dedupe.** The workouts side appends, using a ledger plus
  a start-time (minute) prefix to block cross-source duplicates (localized JSON
  names vs English `.hae` names).
- **iCloud dataless placeholders.** iCloud files may be placeholders whose bytes
  arrive late even after `brctl download`, causing read failures (EDEADLK).
  Re-download + short retry defends against this.
- **Self-check warnings.** Values present in the raw payload but missing from the
  output are written to `*_warnings.md` rather than silently dropped.
- **Large re-exports lag.** Re-exporting many days at once queues in the HAE app
  and trickles up over hours — normal, don't re-trigger; keep the app open to
  flush faster.

### Daily briefing cron
Register one daily job (OpenClaw `cron` tool, or a launchd/cron for Claude Code)
that runs the parsers and reports the latest day. Single run, no polling, no
nagging about missing data.

### Privacy & security
No personal values or identifiers in this repo — code only. Real data and secrets
are `.gitignore`d.

## License
MIT — see [LICENSE](LICENSE).
