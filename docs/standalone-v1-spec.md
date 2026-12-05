# Standalone job crawler v1 specification

This specification defines the v1 architecture, module contracts, terminal UX,
and 3-stage swarm execution plan to turn `job-crawler` into a standalone,
local-first Python CLI application branded **PashasJobAgent**. Each swarm worker
uses this document as its authoritative contract while retaining freedom to plan
and implement the internals of its assigned module.

> **Note:** This document builds on
> [standalone-proposal.md](./standalone-proposal.md) and locks the concrete v1
> decisions needed for autonomous parallel execution.

## Goals and v1 scope

The v1 milestone delivers the complete local workflow from CV ingestion to
recurring job digests, without requiring OpenClaw, while keeping the existing
OpenClaw skill and tests working without regression.

- **In scope for v1:**
  - Installable Python 3.12+ package (`job-crawler` CLI) managed with `uv`.
  - Branded **PashasJobAgent** interactive terminal interface with a bright
    pink/magenta color system inspired by modern AI CLIs (Codex, Claude Code,
    and Antigravity CLI).
  - CV onboarding (`pdf`, `md`, `txt`) with explicit pre-LLM privacy disclosure,
    LLM-suggested tracks, interactive track editing, and validated YAML config
    stored outside the repository.
  - Configurable deterministic pipeline (dynamic tracks, weights, countries,
    employer targets, and eligibility gates) with backward-compatible wrappers
    for existing scripts.
  - Failure-isolated discovery across Greenhouse, Lever, Bindeleddet, optional
    Brave Search API, and optional Agent-Reach LinkedIn staging.
  - Two-stage bounded posting verification and structured LLM evidence
    extraction.
  - Terminal output and direct Telegram Bot API delivery with 4,096-character
    card-boundary splitting and chunk-level partial-send recovery.
  - Diagnostics (`doctor`) and copy-pasteable `cron` and macOS `launchd`
    scheduling snippets (`schedule`).
- **Out of scope for v1:**
  - Hosted multi-user web service, web dashboard, or interactive Telegram bot
    command listener.
  - Browser/Playwright scraping of national job boards (`finn.no`, `jobs.ch`,
    `gradireland`).
  - Automatic mutation of the user's system crontab or launchd agents.
  - General-purpose third-party plugin loader.

## Technology stack and conventions

All modules must standardize on the following stack so parallel workers don't
introduce conflicting libraries or patterns.

| Concern | Standard choice | Notes |
| --- | --- | --- |
| Python & packaging | Python 3.12+, `uv`, `src/` layout | Set `package = true` in `pyproject.toml`; expose `job-crawler` script. |
| Models & validation | `pydantic` (>= 2) | Use Pydantic v2 models for config, LLM payloads, jobs, and delivery state. |
| Configuration format | `pyyaml` (`yaml.safe_load` / `safe_dump`) | User-editable YAML for `profile.yaml` and `sources.yaml`. |
| Secrets loading | `python-dotenv` + environment variables | Never persist API keys or bot tokens into YAML config files. |
| HTTP client | `httpx` | Use explicit timeouts, clean User-Agent headers, and isolated error handling. |
| LLM SDK | `openai` (OpenAI-compatible client) | Configurable `base_url`, `api_key`, and `model` behind an `LLMClient` protocol. |
| CV parsing | `pypdf` + stdlib UTF-8 text reading | Support `.pdf`, `.md`, and `.txt` files. |
| CLI & interactive UI | `typer`, `rich`, `questionary` | Provide `--non-interactive` and `--plain` fallbacks. |
| Testing | `pytest` + existing `unittest` suite | Mock all network, LLM, and Telegram calls in automated tests. |

## Repository layout and module ownership

To prevent merge conflicts during parallel swarm execution, Stage 1 creates the
package skeleton and Stage 2 assigns each worker an exclusive set of files.

```text
src/job_crawler/
├── __init__.py
├── models/                 # Stage 1 (frozen shared Pydantic contracts)
│   ├── __init__.py
│   ├── profile.py          # CandidateProfile, TrackConfig, HardGates, Limits
│   ├── source.py           # SourcesConfig, SourceAttempt, RawLead
│   ├── job.py              # VerifiedCandidate, LedgerRecord, DigestArtifact
│   ├── delivery.py         # DeliveryChunk, DeliveryRecord, DeliveryResult
│   └── llm.py              # LLMClient protocol, CVAnalysisResult, PostingEvidence
├── config/                 # Stage 1 (XDG paths, YAML loader, legacy defaults, env secrets)
│   ├── __init__.py
│   ├── paths.py
│   ├── loader.py
│   ├── defaults.py
│   └── secrets.py
├── pipeline/               # Stage 2 worker: pipeline
│   ├── __init__.py
│   ├── normalize.py
│   ├── gates.py
│   ├── scoring.py
│   ├── selection.py
│   ├── ledger.py
│   ├── render.py
│   └── runner.py
├── llm/                    # Stage 2 worker: onboarding
│   ├── __init__.py
│   └── openai_client.py
├── onboarding/             # Stage 2 worker: onboarding
│   ├── __init__.py
│   ├── cv_extract.py
│   ├── prompts.py
│   └── wizard.py
├── sources/                # Stage 2 worker: sources
│   ├── __init__.py
│   ├── base.py             # SourceAdapter & SearchProvider protocols
│   ├── bindeleddet.py
│   ├── greenhouse.py
│   ├── lever.py
│   ├── brave_search.py
│   ├── linkedin_staging.py
│   └── registry.py
├── extraction/             # Stage 2 worker: sources
│   ├── __init__.py
│   ├── prefilter.py
│   ├── fetcher.py
│   └── evidence.py
├── delivery/               # Stage 2 worker: delivery
│   ├── __init__.py
│   ├── base.py             # DeliveryChannel protocol
│   ├── splitter.py
│   ├── terminal.py
│   ├── telegram.py
│   ├── store.py
│   └── schedule.py
└── cli/                    # Stage 2 worker: cli-ui (final wiring in Stage 3)
    ├── __init__.py
    ├── theme.py            # PashasJobAgent bright-pink visual palette
    ├── banner.py           # Startup wordmark & status panel
    ├── components.py       # Progress panels, summary tables, terminal cards
    └── app.py              # Typer CLI: init, run, deliver, doctor, schedule
```

## Configuration, state, and secrets

User configuration and runtime state must live outside the installed package
source tree so users can reinstall or upgrade the package without losing
profiles or job history.

- **Configuration directory:** Defaults to `~/.config/job-crawler/` (or
  `$XDG_CONFIG_HOME/job-crawler/`). Contains `profile.yaml` and `sources.yaml`.
- **State directory:** Defaults to `~/.local/share/job-crawler/` (or
  `$XDG_DATA_HOME/job-crawler/`). Contains `jobs.json` (v2 ledger),
  `deliveries.json`, `source_health.json`, and `last_digest.txt`.
- **Overrides:** Setting `JOB_CRAWLER_HOME` redirects both config
  (`$JOB_CRAWLER_HOME/config/`) and state (`$JOB_CRAWLER_HOME/state/`). CLI
  flags `--config-dir` and `--state-dir` take highest precedence.
- **Secrets:** Load credentials strictly from process environment variables or a
  local `.env` file (`$JOB_CRAWLER_HOME/.env`, `~/.config/job-crawler/.env`, or
  working directory `.env`):
  - `OPENAI_API_KEY` (required for LLM onboarding and evidence extraction)
  - `OPENAI_BASE_URL` (optional; enables OpenRouter, Gemini OpenAI-compatible
    endpoints, or local Ollama)
  - `OPENAI_MODEL` (optional default model override)
  - `BRAVE_API_KEY` (optional; enables web search discovery)
  - `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (required only for Telegram
    delivery)

## Shared data contracts

Stage 1 must define and freeze these Pydantic models and protocols in
`src/job_crawler/models/` before Stage 2 workers begin.

### Candidate profile (`profile.py`)

`CandidateProfile` replaces every hardcoded rule previously embedded in
`scripts/job_pipeline.py`.

- `candidate`: `name` (optional), `summary`, `graduation_year` (optional),
  `languages` (list of strings), `work_authorization` (list of strings),
  `relocation` (boolean or note).
- `tracks`: non-empty list of `TrackConfig`, each with:
  - `id` (slug, such as `ai_research` or custom `climate_ml`)
  - `name` (display label)
  - `icon` (single emoji, default `🎯`)
  - `description` (short explanation)
  - `base_points` (int, default `24`)
  - `title_keywords`, `body_keywords`, `search_queries` (lists of strings)
  - `require_priority_employer` (bool, default `false`)
- `skill_signals`: list of `SkillSignal(label, terms, points)` plus optional
  `cross_bonuses` (such as `ML∩quant`).
- `geography`: `primary_countries` (ISO-2 uppercase codes, normalizing `GB` to
  `UK`), `secondary_countries`, `preferred_cities`, `remote_ok` (bool).
- `seniority_targets`: list of target levels (for example `internship`,
  `graduate`, `junior`).
- `hard_gates`: `allow_phd_required` (`false`), `allow_security_clearance`
  (`false`), `max_years_required` (`5`), `max_stale_days` (`42`),
  `exclude_senior_titles` (`true`), `exclude_pure_frontend` (`true`),
  `exclude_nontechnical_pm` (`true`).
- `priority_employers`: list of `EmployerTarget(name, aliases, markets,
  category)`, with a helper to load defaults from `employer_targets.json`.
- `limits`: `max_results` (`20`), `max_per_country` (`6`), `max_per_employer`
  (`4`), `minimum_score` (`55`), `max_digest_chars` (`12000`),
  `max_llm_extractions` (`50`).
- `coverage`: `mode` (`"warn"` default in standalone runs, `"error"` in legacy
  OpenClaw mode), `minimum_per_country` (optional map of country code to int).
- `delivery`: `default_channel` (`"terminal"` or `"telegram"`).

### Sources, leads, and candidates (`source.py`, `job.py`)

Discovery emits `RawLead` records; verification transforms shortlisted leads
into `VerifiedCandidate` records compatible with the deterministic pipeline.

- `SourcesConfig`: enables or disables `bindeleddet`, `greenhouse` (list of
  board slugs and default countries), `lever` (list of board slugs and default
  countries), `brave_search` (enabled flag, max queries per run, max results
  per query), and `linkedin_staging` (enabled flag, path to
  `linkedin_candidates.json`, max age hours defaulting to `24`).
- `SourceAttempt`: `id`, `country`, `status` (`ok`, `nothing_new`, `blocked`,
  `stale`, `error`, `skipped`), `fetched_count`, `new_count`, and optional
  `warning`.
- `RawLead`: `title`, `company`, `location`, `country` (optional), `url`,
  `alternate_urls`, `source_id`, `description` (optional full text or snippet),
  `posted_at`, `deadline`, `rolling`, `needs_page_fetch` (bool), and
  `evidence_verified` (default `false`).
- `VerifiedCandidate`: all fields accepted by `scripts/job_pipeline.py`
  (`title`, `company`, `location`, `country`, `url`, `alternate_urls`,
  `source`, `description`, `requirements`, `skills`, `lane`, `seniority`,
  `posted_at`, `deadline`, `rolling`, `open`, `phd_required`,
  `security_clearance`, `years_required`, `language_requirement`,
  `work_authorization`, `why`, `employer_tier`, `employer_evidence`,
  `employer_evidence_url`, `compensation`, `compensation_basis`,
  `compensation_source_url`, `evidence_verified`, `manual_score_adjustment`).

### Delivery state (`delivery.py`)

Delivery state is persisted independently from job discovery so failed sends
can resume cleanly without suppressing unseen jobs.

- `DeliveryChunk`: `index`, `text`, `job_urls`, `status` (`pending`, `sent`,
  `failed`), `attempts`, `sent_at`, `telegram_message_id`, `last_error`.
- `DeliveryRecord`: `delivery_id`, `created_at`, `channel` (`terminal`,
  `telegram`), `digest_hash`, `selected_urls`, `chunks` (list of
  `DeliveryChunk`), `status` (`pending`, `partially_sent`, `delivered`,
  `failed`).

## Module specifications

Each Stage 2 worker owns one of the following five modules. Workers must plan
their internal design, follow the shared contracts from Stage 1, and ship
comprehensive unit tests.

### Module 1: Configurable deterministic pipeline (`pipeline` worker)

Refactor the core logic from `scripts/job_pipeline.py` into
`src/job_crawler/pipeline/` while keeping zero regressions in existing tests.

- Replace hardcoded lanes, icons, lane weights, skill terms, priority
  countries, preferred cities, employer targets, and hard-gate thresholds with
  values from `CandidateProfile`.
- Support arbitrary custom tracks end to end: track matching/inference, scoring
  weights, diversity selection (represent each configured track when eligible
  matches exist), and digest summary/card rendering (using each track's `icon`
  and `name`).
- Support `coverage.mode`: emit structured warnings in `"warn"` mode (default
  for standalone runs) and raise `ValueError` in `"error"` mode (default for
  the legacy wrapper and `--strict-coverage`).
- Extend the v2 ledger (`jobs.json`) to support `pending_delivery` status
  alongside `reported`, `eligible_unreported`, `rejected`, and `legacy_seen`:
  - Standalone runs with deferred delivery record selected jobs as
    `pending_delivery` until delivery confirms success, then promote them to
    `reported`.
  - Keep suppression behavior unchanged: `reported` and `legacy_seen` jobs are
    suppressed unless `content_hash` changes; `pending_delivery` jobs are also
    avoided as duplicates while delivery is in flight unless explicitly retried.
- Convert `scripts/job_pipeline.py` into a thin backward-compatible CLI wrapper
  using a built-in legacy default profile that mirrors the current
  OpenClaw persona and `employer_targets.json`. All tests in
  `tests/test_job_pipeline.py` must pass unchanged.

### Module 2: LLM client and CV onboarding (`onboarding` worker)

Implement the `LLMClient` adapter and the end-to-end CV onboarding flow in
`src/job_crawler/llm/` and `src/job_crawler/onboarding/`.

- **LLM client (`llm/openai_client.py`):**
  - Wrap the official `openai` Python SDK with configurable `api_key`,
    `base_url`, `model`, and timeout.
  - Provide a typed structured-output helper (`complete_json(system, user,
    response_model)`) that parses JSON, validates it against a Pydantic model,
    and retries malformed JSON or transient network errors with bounded backoff.
  - Surface clear, actionable errors when `OPENAI_API_KEY` is missing or
    rejected.
- **CV extraction (`onboarding/cv_extract.py`):**
  - Extract clean plain text from `.pdf` (via `pypdf`), `.md`, and `.txt` files.
  - Reject empty, unreadable, or unsupported files with clear messages.
- **Pre-LLM privacy disclosure:**
  - Before the first LLM request during `init`, display the CV filename,
    approximate character count, target provider endpoint (`base_url` or
    OpenAI default), and model name, and explain what text is sent.
  - Require explicit user confirmation before sending (or `--accept-disclosure`
    in `--non-interactive` mode).
- **Interactive onboarding wizard (`onboarding/wizard.py`):**
  - Send extracted CV text to the LLM to suggest 3 to 6 career tracks with
    short explanations, inferred technical skills, and suggested search queries.
  - Let the user select, deselect, edit, or add custom tracks via `questionary`
    checkboxes and prompts (styled with the bright-pink CLI theme).
  - Explicitly confirm rather than silently guess: primary and secondary
    countries, relocation preferences, target seniority levels, language
    skills, work authorization notes, hard-gate settings, initial source
    boards, and default delivery channel (`terminal` or `telegram`).
  - Support `--non-interactive --yes --accept-disclosure` (with optional flags
    for countries, seniority, and delivery) for automated testing and scripting.
  - Write validated `profile.yaml` and `sources.yaml` to the configured config
    directory.

### Module 3: Source adapters and bounded extraction (`sources` worker)

Implement failure-isolated discovery adapters and two-stage posting
verification in `src/job_crawler/sources/` and `src/job_crawler/extraction/`.

- **Source adapters (`sources/`):**
  - `GreenhouseAdapter`: fetches
    `https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true`,
    strips HTML cleanly, and emits `RawLead` objects with canonical job URLs.
  - `LeverAdapter`: fetches
    `https://api.lever.co/v0/postings/{slug}?mode=json`, extracts posting text,
    location, and canonical URL.
  - `BindeleddetAdapter`: reuses the `https://apiv2.bindeleddet.no/jobs/` logic
    and canonical `https://bindeleddet.no/jobs/{id}/` URL invariant. Keep
    root `fetch_bindeleddet.py` working as a compatible entrypoint.
  - `BraveSearchAdapter` behind a `SearchProvider` protocol: builds bounded
    queries from the active profile's custom tracks and primary countries using
    Brave Web Search API. If `BRAVE_API_KEY` is unset, emit a `skipped`
    `SourceAttempt` with a clear warning and continue.
  - `LinkedInStagingAdapter`: optionally reads fresh
    `state/linkedin_candidates.json` (schema version 1, completed or partial
    run, `fetched_at` within 24 hours). On missing, stale, or failed staging,
    emit a warning `SourceAttempt` and continue. Keep
    `scripts/fetch_linkedin.py` and `tests/test_linkedin*.py` passing unchanged.
  - Every adapter must isolate network, HTTP, and parse failures into
    `SourceAttempt(status="error" | "blocked")` so one failing source never
    aborts a run.
- **Two-stage bounded extraction (`extraction/`):**
  - **Stage A (deterministic pre-filter):** Canonicalize URLs, suppress leads
    already `reported` or `legacy_seen` in `jobs.json`, pre-filter by country,
    obvious senior-title exclusions, and track keyword overlap, and cap the
    shortlist at `profile.limits.max_llm_extractions` (default `50`).
  - **Stage B (verification and LLM evidence extraction):**
    - For leads with `needs_page_fetch=True` (such as Brave Search results),
      fetch the canonical URL with `httpx`, verify a live HTTP 200 response,
      strip HTML to readable text, and detect closed-posting phrases.
    - Invoke `LLMClient.complete_json` on each verified posting text to extract
      structured `PostingEvidence` (`open`, `deadline`, `rolling`,
      `phd_required`, `security_clearance`, `years_required`, `seniority`,
      `lane`, `skills`, `language_requirement`, `work_authorization`,
      `compensation`, `compensation_basis`, `why`).
    - Enforce the strict anti-hallucination prompt contract: missing evidence
      must remain `null`, never inferred or invented.
    - Set `evidence_verified=True` only when full posting text was inspected.

### Module 4: Delivery, recovery, and scheduling (`delivery` worker)

Implement terminal and Telegram delivery, chunk-level retry state, and
scheduling snippet generation in `src/job_crawler/delivery/`.

- **Digest splitter (`splitter.py`):**
  - Split any digest exceeding 4,096 characters into ordered chunks of at most
    4,096 characters (leaving a small safety margin, such as 4,000 characters).
  - Always split on whole job-card boundaries (blank lines between cards) so a
    single job card is never cut in half, while preserving the header on chunk
    1 and the source footer on the final chunk. Track which `job_urls` appear
    in each chunk.
- **Telegram channel (`telegram.py`):**
  - Send plain Unicode text directly via the Telegram Bot API `sendMessage`
    endpoint using `httpx` (with `disable_web_page_preview=True` and no
    Markdown parse mode so characters in URLs or titles never break sending).
  - Retry transient HTTP 429 (`retry_after`) and 5xx/network errors with
    bounded backoff.
- **Chunk-aware delivery store (`store.py`):**
  - Persist `DeliveryRecord` entries atomically to `deliveries.json`.
  - When sending a digest, update each chunk's status (`sent` with
    `telegram_message_id`, or `failed` with `last_error`) immediately after
    each Telegram API call.
  - On partial failure, mark the record `partially_sent` so already-sent chunks
    are never re-sent. On retry (`deliver --retry`), resume strictly from the
    first chunk whose status is not `sent`.
  - Provide a clean coordinator helper that promotes `selected_urls` in
    `jobs.json` from `pending_delivery` to `reported` only after all chunks in
    the `DeliveryRecord` reach `sent`.
- **Terminal channel (`terminal.py`):**
  - Renders the digest cleanly to stdout (supporting both styled interactive
    display and exact plain-text digest output) and marks delivery complete.
- **Scheduling generator (`schedule.py`):**
  - Generate ready-to-paste `cron` and macOS `launchd` `.plist` snippets
    pointing to the resolved `job-crawler` binary, config/state directories,
    and log file path. Never modify system crontabs or `~/Library/LaunchAgents`.

### Module 5: PashasJobAgent CLI and visual identity (`cli-ui` worker)

Implement the branded **PashasJobAgent** terminal experience and the 5-command
Typer CLI in `src/job_crawler/cli/`, plus sample configuration files in
`docs/examples/`.

#### Visual design and branding

The interactive CLI must feel crisp, modern, and intentional, inspired by
Codex, Claude Code, and Antigravity CLI interfaces.

- **Startup banner (`banner.py`):**
  - Display a prominent, clean branded header reading **`PashasJobAgent`** when
    launched interactively (using bold Unicode/ASCII block lettering or a
    sharp rounded `Rich` panel with a hot-pink border).
  - Include a compact metadata bar inside or directly beneath the header
    showing version, active config path, configured LLM model, and default
    delivery mode.
- **Bright pink color palette (`theme.py`):**
  - Primary brand accent: hot pink / neon magenta (`#FF4FD8` / `bright_magenta`)
    for the `PashasJobAgent` wordmark, panel borders, active prompts, and
    selection markers.
  - Supporting accents: electric cyan (`#38BDF8`) for step names, source IDs,
    and URLs; bright orchid (`#C084FC`) for track tags; bright mint (`#4ADE80`)
    for success checks; warm amber (`#FBBF24`) for warnings and caveats; coral
    red (`#FB7185`) for errors; muted gray (`bright_black`) for secondary copy
    and rules.
  - Export a matching `questionary.Style` object so interactive onboarding
    checkboxes and prompts share the exact bright-pink aesthetic.
- **Rich interactive components (`components.py`):**
  - Live `Rich` spinners and progress indicators for source fetching and LLM
    evidence extraction.
  - Clean bordered summary panels and aligned tables for `doctor` checks,
    source health, and post-run match summaries.
  - Styled terminal job cards for interactive `--terminal` previews.
- **Graceful plain-mode degradation:**
  - Automatically disable banners, spinners, and ANSI colors when stdout is
    not a TTY, when `NO_COLOR` is set, or when `--plain` / `--no-color` is
    passed.
  - Keep `last_digest.txt` and Telegram payloads strictly plain Unicode (no
    ANSI codes or forbidden Markdown) so `validate_digest()` always passes.

#### CLI subcommands (`app.py`)

Expose five focused commands under `job-crawler` (plus global `--config-dir`,
`--state-dir`, and `--plain` options):

1. `job-crawler init`: Run CV onboarding (`--cv PATH`, `--non-interactive`,
   `--yes`, `--accept-disclosure`).
2. `job-crawler run`: Execute discovery, two-stage extraction, deterministic
   gating/ranking, ledger update, and delivery (`--dry-run`, `--no-deliver`,
   `--terminal`, `--strict-coverage`, `--max-extractions N`).
3. `job-crawler deliver`: Retry pending or partially sent deliveries
   (`--retry`) or re-send the latest validated digest (`--latest`).
4. `job-crawler doctor`: Inspect config validation, environment variables,
   ledger and delivery store health, and optional live connectivity checks
   (`--check-network`).
5. `job-crawler schedule`: Print copy-pasteable `cron` or macOS `launchd`
   snippets (`--format cron|launchd`).

## Pre-commit quality gate (`codex-review-gate`)

Every commit produced during Stage 1, Stage 2, and Stage 3 must pass the local
`codex-review-gate` skill before running `git commit`.

1. Complete the subtask implementation and run all relevant unit and regression
   tests locally (`uv run pytest -v` and
   `uv run python -m unittest discover -s tests -v`).
2. Stage intended files (`git add -A`) and confirm `git status` contains no
   stray temporary files or secrets.
3. Run the bundled Codex review gate script from the worker's working
   directory:

   ```bash
   /Users/pasha/.gemini/config/skills/codex-review-gate/scripts/codex-review.sh \
     --staged \
     --task "<concise module summary and acceptance criteria>"
   ```

   The script uses a cross-process lockfile so parallel Stage 2 workers safely
   serialize Codex CLI calls without colliding on rate limits.
4. Follow the verdict strictly:
   - **Exit code `0` (`approved: true`):** Commit the staged changes.
   - **Exit code `1` (`approved: false`):** Fix every valid item in
     `blocking_issues`, re-run tests, re-stage, and re-run the review script
     (maximum 3 rounds; escalate to the coordinator if still unapproved after 3
     rounds—never force-commit unapproved code).
   - **Exit code `2` (tool/environment error):** Do not skip review. Retry once
     if transient; otherwise stop and escalate the blocker to the coordinator.

## 3-stage swarm execution plan

Execute the build autonomously on a single feature branch
(`feat/standalone-v1`) in three sequential stages, with no human checkpoint
required between stages.

### Stage 1: Foundation

The coordinator (or a single foundation worker) establishes the shared base on
`feat/standalone-v1`:

1. Create branch `feat/standalone-v1` from the current HEAD.
2. Convert `pyproject.toml` to an installable `src/` package with the locked
   dependencies and `job-crawler` console script, and update `uv.lock`.
3. Create all shared Pydantic models in `src/job_crawler/models/`, config path
   and YAML loading helpers in `src/job_crawler/config/`, and minimal protocol
   stubs for the Stage 2 packages.
4. Verify `uv run python -m unittest discover -s tests -v` passes.
5. Pass `codex-review-gate` and commit the Stage 1 foundation on
   `feat/standalone-v1`.

### Stage 2: Parallel module swarm

Spawn five module workers in parallel from the Stage 1 commit, each in an
isolated `share` workspace:

| Worker name | Owned paths | Core acceptance bar |
| --- | --- | --- |
| `pipeline` | `src/job_crawler/pipeline/`, `scripts/job_pipeline.py`, `tests/test_pipeline_v1.py` | Configurable custom tracks, `pending_delivery` ledger status, warn/error coverage mode, all legacy `test_job_pipeline.py` tests green. |
| `onboarding` | `src/job_crawler/llm/`, `src/job_crawler/onboarding/`, `tests/test_llm_client.py`, `tests/test_onboarding.py` | `OpenAICompatClient`, PDF/MD/TXT extraction, pre-LLM disclosure gate, interactive + `--non-interactive` wizard writing valid YAML. |
| `sources` | `src/job_crawler/sources/`, `src/job_crawler/extraction/`, `fetch_bindeleddet.py`, `scripts/fetch_linkedin.py`, `tests/test_sources.py`, `tests/test_extraction.py` | Greenhouse, Lever, Bindeleddet, optional Brave Search, optional LinkedIn staging, failure isolation, bounded 2-stage extraction, legacy LinkedIn tests green. |
| `delivery` | `src/job_crawler/delivery/`, `tests/test_delivery.py` | 4,096-char card-boundary splitter, Telegram Bot API with retries, chunk-level `deliveries.json` recovery, ledger promotion, cron/launchd snippet generator. |
| `cli-ui` | `src/job_crawler/cli/`, `docs/examples/`, `tests/test_cli_ui.py` | `PashasJobAgent` banner & bright-pink Rich/Questionary theme, clean `--plain`/`NO_COLOR` fallback, all 5 Typer subcommands + sample YAML/`.env.example`. |

Every Stage 2 worker must plan its own internal design, implement its module,
write mocked unit tests, pass local tests, pass `codex-review-gate`, and commit
in its isolated workspace before reporting completion to the coordinator.

### Stage 3: Integration, verification, and push

Once all five Stage 2 workers complete, the coordinator integrates and ships
`feat/standalone-v1`:

1. Merge all five Stage 2 worker commits into `feat/standalone-v1` and resolve
   any minor cross-module seams.
2. Wire the real Stage 2 services into `src/job_crawler/cli/app.py` for `init`,
   `run`, `deliver`, `doctor`, and `schedule`, and add a concise `README.md`
   covering installation, `.env` setup, usage, and OpenClaw compatibility.
3. Add `tests/test_e2e_standalone.py` verifying the full offline end-to-end
   flow: `init --non-interactive` on a sample CV, `run` with mocked
   Greenhouse/Lever/Bindeleddet/Brave/HTML/LLM/Telegram, a simulated mid-digest
   Telegram chunk failure, `deliver --retry` resuming cleanly from the failed
   chunk, ledger promotion to `reported`, `doctor`, and `schedule`.
4. Run the full test suite (`uv run python -m unittest discover -s tests -v` and
   `uv run pytest -v`) and verify `uv run job-crawler --help` renders cleanly.
5. Pass `codex-review-gate`, commit integration on `feat/standalone-v1`, and
   push `feat/standalone-v1` to `origin`.
