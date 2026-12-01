# Standalone job crawler proposal

Status: proposal, not implemented. Assessment date: 2026-12-02.

## Idea

Turn the existing OpenClaw skill into a standalone, local-first Python application:

1. Provide a CV through a CLI.
2. Have an LLM analyze the candidate's experience and suggest career tracks, with explanations.
3. Let the user select, edit, or add tracks and confirm their search preferences.
4. Discover live jobs, verify their requirements, rank matches, and suppress duplicates.
5. Deliver recurring digests through Telegram or other optional integrations.

Keep the project small enough to maintain as a polished personal project. OpenClaw can remain an optional interface to the same core.

## Proposed user experience

These commands illustrate the intended interface; they do not exist yet.

```text
job-crawler init --cv ./cv.pdf

Analyzing experience, skills, and interests…

Suggested tracks:
[x] ML / AI engineering
[x] Time-series research
[ ] Quantitative research
[x] Data science
[+] Add your own

Preferred countries? …
Internship, graduate, junior? …
Delivery: terminal / Telegram
```

After setup, `job-crawler run` would execute a search using the approved profile. A scheduled invocation would run the same workflow and deliver its digest.

Location preferences, relocation, language skills, and work authorization should be confirmed explicitly rather than guessed from a CV. Before the first LLM request, setup should explain what CV content will be sent to the configured provider.

## Existing foundation

The repository already contains reusable standalone components:

- `scripts/job_pipeline.py`: normalization, eligibility gates, scoring, deduplication, diversity selection, job history, digest rendering, and validation.
- `fetch_bindeleddet.py`: a deterministic source collector.
- `scripts/fetch_linkedin.py`: a collector that invokes Agent-Reach rather than OpenClaw directly.
- `scripts/schedule_linkedin.py`: an existing cron integration for LinkedIn prefetch.
- Tests for the pipeline and LinkedIn integration.

OpenClaw currently supplies the broader job discovery and evidence review, orchestration, scheduled agent execution, and final Telegram delivery. Much of the source registry describes actions for an agent rather than implemented source adapters.

The current Python pipeline also hardcodes career lanes, skill signals, country preferences, and eligibility rules. Generating a new `profile.md` alone would not change those rules.

## Required work

| Area | Changes |
| --- | --- |
| CV onboarding | Extract text, request structured suggestions from an LLM, validate the response, and let the user approve or edit the resulting profile. |
| Configurable matching | Move tracks, skills, countries, employer preferences, and candidate-specific eligibility rules into validated configuration. Custom tracks must affect queries, classification, scoring, and digest rendering. |
| Standalone discovery | Implement bounded search, fetching, optional browser access, evidence extraction, source failure handling, and live-posting verification. |
| Packaging | Create an installable Python package and CLI, with user configuration and state stored outside the installed source tree. |
| Scheduling and delivery | Add direct Telegram delivery, scheduling guidance, credential setup, retries, and delivery status tracking. |
| Project polish | Document installation and operation, provide sample configuration, add useful diagnostics, and test the new workflow. |

LLMs should interpret CVs and posting evidence. Explicit application logic should enforce eligibility, calculate scores, deduplicate jobs, and manage delivery. Missing evidence should remain unknown rather than become an invented fact.

Delivery needs its own state: the existing pipeline marks selected jobs as reported when it commits, before OpenClaw sends the digest. A standalone runner should retain pending deliveries and mark them delivered after successful sending, including handling partially sent digests.

## Integrations without OpenClaw

Telegram does not require OpenClaw. Its [HTTP Bot API](https://core.telegram.org/bots/api) supports sending messages directly. The application would need to split the current digest, which can reach 12,000 characters, into messages within Telegram's 4,096-character text limit.

If interactive Telegram commands are added later, [long polling](https://core.telegram.org/bots/api#getupdates) can receive updates without a public webhook server. Sending scheduled digests alone does not require a continuously running bot listener.

Scheduled searches still require a machine to be running at the scheduled time. The existing server could run the CLI through cron or another operating-system scheduler.

Other delivery channels can be added as small adapters around the same digest output. Each channel still needs its own credentials and service-specific behavior.

## Suggested first-version architecture

Start with one Python package containing:

- A CLI for setup and running searches.
- A validated, editable local candidate profile and track configuration.
- One LLM provider integration initially.
- A small collection of dependable source adapters and bounded discovery steps.
- The existing deterministic pipeline, refactored to accept configuration.
- Local job history and delivery state.
- Terminal output and optional Telegram delivery.

Keep OpenClaw support as a thin wrapper around the same application. Avoid introducing a hosted multi-user service, web dashboard, or general-purpose plugin framework into the first version.

## Estimated effort

These are rough planning estimates for one developer familiar with the repository. The rows describe cumulative scope, not additive phases.

| Scope | Focused development time |
| --- | --- |
| Working personal version: CV setup, editable tracks, a few reliable sources, and Telegram digests | 5–10 days |
| Polished pet project: clean installation, useful errors, documentation, tests, reliable scheduling, and recovery | 3–5 weeks total |
| Broad discovery comparable to today's agent-assisted workflow | 4–8+ weeks total, plus ongoing source maintenance |

Reliable discovery is the largest uncertainty. Job boards differ in structure, freshness, access restrictions, and available evidence. The current LinkedIn setup already requires user authentication and compatibility patches, so it should remain optional and source failures should not stop the rest of a run.

The standalone application would also need its own configured LLM access and potentially a search provider, with usage costs depending on provider choices and crawl volume.

## Recommended implementation order

1. Extract a configurable core while preserving existing pipeline behavior and tests.
2. Add CLI onboarding, CV text extraction, structured track suggestions, and profile review.
3. Implement a complete run using a small set of reliable sources and verified posting evidence.
4. Add direct Telegram delivery with pending-delivery recovery and scheduling instructions.
5. Improve installation, diagnostics, documentation, and end-to-end coverage.
6. Expand source coverage and add integrations as practical needs emerge.

The first milestone should deliver the complete CV → chosen tracks → recurring digest experience with limited, dependable source coverage.
