"""End-to-end deterministic pipeline orchestration."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from job_crawler.models.job import DigestArtifact, SelectedJob, VerifiedCandidate
from job_crawler.models.profile import CandidateProfile, normalize_country_code
from job_crawler.models.source import SourceAttempt, SourceStatus
from job_crawler.pipeline.gates import hard_gate, validate_coverage
from job_crawler.pipeline.ledger import (
    coalesce_candidates,
    previous_record,
    update_ledger,
)
from job_crawler.pipeline.normalize import (
    canonicalize_date_value,
    canonicalize_url,
    clean_text,
    content_hash,
    infer_lane,
    infer_seniority,
    legacy_content_hashes,
    normalize_job_country,
)
from job_crawler.pipeline.render import render_digest, validate_digest
from job_crawler.pipeline.scoring import score_job
from job_crawler.pipeline.selection import select_diverse

_VALID_SOURCE_STATUSES: frozenset[str] = frozenset(
    {"ok", "nothing_new", "blocked", "stale", "error", "skipped"}
)


@dataclass(frozen=True)
class PipelineRunResult:
    """Structured output of a deterministic pipeline run."""

    artifact: DigestArtifact
    eligible: tuple[dict[str, Any], ...]
    processed: tuple[dict[str, Any], ...]
    selected: tuple[dict[str, Any], ...]
    coverage_warnings: tuple[str, ...]


def prepare_candidates(
    candidates_or_payload: Sequence[VerifiedCandidate | Mapping[str, Any]] | Mapping[str, Any],
    ledger: Mapping[str, Any],
    now: datetime,
    profile: CandidateProfile,
    *,
    minimum_score: int | None = None,
    legacy_mode: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Normalize, suppress duplicates, apply hard gates, and score candidate records."""
    if isinstance(candidates_or_payload, Mapping):
        raw_candidates = candidates_or_payload.get("candidates") or ()
        min_score = (
            minimum_score
            if minimum_score is not None
            else int(candidates_or_payload.get("minimum_score", profile.limits.minimum_score))
        )
    else:
        raw_candidates = candidates_or_payload
        min_score = (
            minimum_score if minimum_score is not None else profile.limits.minimum_score
        )
    if not isinstance(raw_candidates, Sequence) or isinstance(raw_candidates, (str, bytes)):
        raw_candidates = ()

    eligible: list[dict[str, Any]] = []
    processed: list[dict[str, Any]] = []

    for job in coalesce_candidates(raw_candidates, ledger):
        job["url"] = canonicalize_url(clean_text(job.get("url")))
        job["country"] = normalize_job_country(job.get("country"), default="EU")
        job["lane"] = infer_lane(job, profile, legacy_mode=legacy_mode)
        job["seniority"] = infer_seniority(job, legacy_mode=legacy_mode)

        previous = previous_record(job, ledger)
        current_hash = content_hash(job)

        if previous and previous.get("status") == "pending_delivery":
            job["status"] = "pending_delivery"
            job["content_hash"] = previous.get("content_hash") or current_hash
            processed.append(job)
            continue

        if previous and previous.get("status") in {"reported", "legacy_seen"}:
            prev_hash = previous.get("content_hash")
            if prev_hash in {None, current_hash} or prev_hash in legacy_content_hashes(job):
                job["status"] = previous["status"]
                job["content_hash"] = current_hash
                processed.append(job)
                continue

        rejection = hard_gate(job, now, profile, legacy_mode=legacy_mode)
        if rejection:
            job["status"] = "rejected"
            job["rejection_reason"] = rejection
            job["content_hash"] = current_hash
            processed.append(job)
            continue

        score, signals = score_job(job, now, profile, legacy_mode=legacy_mode)
        job["score"] = score
        job["signals"] = signals
        job["content_hash"] = current_hash
        job["status"] = "eligible_unreported"
        processed.append(job)
        if score >= min_score:
            eligible.append(job)

    eligible.sort(
        key=lambda item: (
            -item["score"],
            canonicalize_date_value(item.get("deadline")) or "9999",
            item["url"],
        )
    )
    return eligible, processed


def fit_digest_to_limit(
    selected: list[dict[str, Any]],
    sources_or_payload: Sequence[SourceAttempt | Mapping[str, Any]] | Mapping[str, Any],
    now: datetime,
    profile: CandidateProfile,
) -> tuple[list[dict[str, Any]], str]:
    """Render digest and shrink selection while maximizing represented tracks under the char cap."""
    def _try_render(items: list[dict[str, Any]]) -> str | None:
        try:
            return render_digest(items, sources_or_payload, now, profile)
        except ValueError as exc:
            if "chars; limit" in str(exc):
                return None
            raise

    initial = _try_render(selected)
    if initial is not None:
        return list(selected), initial
    if len(selected) <= 1:
        # Re-invoke so the exact ValueError message is raised.
        render_digest(selected, sources_or_payload, now, profile)

    # Measure individual card lengths using an unconstrained profile copy for ordering.
    unconstrained = profile.model_copy(
        update={"limits": profile.limits.model_copy(update={"max_digest_chars": 10_000_000})}
    )
    card_len: list[int] = [
        len(render_digest([job], sources_or_payload, now, unconstrained)) for job in selected
    ]

    # Group candidate indices by track in appearance (rank) order.
    tracks_order: list[str] = []
    by_track: dict[str, list[int]] = {}
    for idx, job in enumerate(selected):
        lane = str(job["lane"])
        if lane not in by_track:
            tracks_order.append(lane)
            by_track[lane] = []
        by_track[lane].append(idx)

    # Build a fitting base set with one card per maximally-represented track:
    # 1. Try highest-ranked card per track.
    # 2. Otherwise try shortest card per track (then upgrade back toward highest-ranked).
    # 3. If all tracks together still don't fit, pack the maximum number of tracks by shortest card.
    best_per_track = [by_track[lane][0] for lane in tracks_order]
    shortest_per_track = {
        lane: min(by_track[lane], key=lambda idx: (card_len[idx], idx))
        for lane in tracks_order
    }

    chosen_indices: list[int]
    if _try_render([selected[i] for i in sorted(best_per_track)]) is not None:
        chosen_indices = sorted(best_per_track)
    else:
        all_shortest = sorted(shortest_per_track[lane] for lane in tracks_order)
        if _try_render([selected[i] for i in all_shortest]) is not None:
            chosen_indices = all_shortest
        else:
            # Greedily pack the maximum number of tracks that fit using each track's shortest card.
            tracks_by_size = sorted(
                tracks_order,
                key=lambda lane: (card_len[shortest_per_track[lane]], by_track[lane][0]),
            )
            chosen_indices = []
            for lane in tracks_by_size:
                candidate_idx = shortest_per_track[lane]
                trial_indices = sorted([*chosen_indices, candidate_idx])
                if _try_render([selected[i] for i in trial_indices]) is not None:
                    chosen_indices = trial_indices

        if not chosen_indices:
            # Even the single shortest card exceeds the limit; raise the standard limit error.
            shortest_single = min(range(len(selected)), key=lambda idx: (card_len[idx], idx))
            render_digest([selected[shortest_single]], sources_or_payload, now, profile)

        # Upgrade each chosen track's representative toward its highest-ranked card when it fits.
        for lane in tracks_order:
            current_in_lane = next((i for i in chosen_indices if selected[i]["lane"] == lane), None)
            if current_in_lane is None:
                continue
            for better_idx in by_track[lane]:
                if better_idx >= current_in_lane:
                    break
                trial_indices = sorted(
                    better_idx if i == current_in_lane else i for i in chosen_indices
                )
                if _try_render([selected[i] for i in trial_indices]) is not None:
                    chosen_indices = trial_indices
                    break

    # Fill any remaining space with unselected cards in original rank order.
    chosen_set = set(chosen_indices)
    for idx in range(len(selected)):
        if idx in chosen_set:
            continue
        trial_indices = sorted([*chosen_indices, idx])
        if _try_render([selected[i] for i in trial_indices]) is not None:
            chosen_indices = trial_indices
            chosen_set.add(idx)

    final_selected = [selected[i] for i in chosen_indices]
    final_message = render_digest(final_selected, sources_or_payload, now, profile)
    return final_selected, final_message


def _safe_country_code(value: object) -> str:
    raw = clean_text(value)
    if not raw:
        return "EU"
    try:
        return normalize_country_code(raw, strict=True)
    except ValueError:
        return "EU"


def _normalize_date_str(value: object) -> str | None:
    canonical = canonicalize_date_value(value)
    return canonical or None


def _to_selected_job(job: Mapping[str, Any]) -> SelectedJob:
    basis = job.get("compensation_basis")
    valid_basis: Literal["employer_disclosed", "estimate"] | None = (
        basis if basis in {"employer_disclosed", "estimate"} else None
    )
    ml_quant_val = job.get("ml_quant")
    return SelectedJob(
        title=clean_text(job.get("title")),
        company=clean_text(job.get("company")),
        location=clean_text(job.get("location")),
        country=_safe_country_code(job.get("country")),
        url=str(job["url"]),
        alternate_urls=tuple(job.get("alternate_urls", ())),
        lane=str(job["lane"]),
        seniority=str(job.get("seniority") or "junior"),
        score=int(job["score"]),
        signals=tuple(job.get("signals", ())),
        why=job.get("why") or job.get("fit_reason"),
        posted_at=_normalize_date_str(job.get("posted_at")),
        deadline=_normalize_date_str(job.get("deadline")),
        rolling=job.get("rolling"),
        work_authorization=job.get("work_authorization"),
        language_requirement=job.get("language_requirement"),
        compensation=job.get("compensation"),
        compensation_basis=valid_basis,
        compensation_source_url=job.get("compensation_source_url"),
        source=job.get("source"),
        ml_quant=ml_quant_val if isinstance(ml_quant_val, bool) else None,
    )


def _to_source_attempt(source: SourceAttempt | Mapping[str, Any]) -> SourceAttempt | None:
    if isinstance(source, SourceAttempt):
        return source
    if not isinstance(source, Mapping):
        return None
    source_id = clean_text(source.get("id"))
    if not source_id:
        return None
    raw_status = clean_text(source.get("status")).lower()
    status: SourceStatus = (
        raw_status if raw_status in _VALID_SOURCE_STATUSES else "ok"  # type: ignore[assignment]
    )
    fetched = source.get("fetched_count", 0)
    new = source.get("new_count", 0)
    return SourceAttempt(
        id=source_id,
        country=_safe_country_code(source.get("country")),
        status=status,
        fetched_count=max(0, int(fetched)) if isinstance(fetched, int) and not isinstance(fetched, bool) else 0,
        new_count=max(0, int(new)) if isinstance(new, int) and not isinstance(new, bool) else 0,
        warning=clean_text(source.get("warning")) or None,
    )


def run_pipeline(
    candidates: Sequence[VerifiedCandidate | Mapping[str, Any]],
    sources: Sequence[SourceAttempt | Mapping[str, Any]],
    profile: CandidateProfile,
    ledger: dict[str, Any],
    *,
    now: datetime | None = None,
    strict_coverage: bool = False,
    max_results: int | None = None,
    minimum_score: int | None = None,
    commit_ledger: bool = False,
    selected_status: Literal["reported", "pending_delivery"] = "pending_delivery",
    legacy_mode: bool = False,
) -> PipelineRunResult:
    """Run coverage validation, gating, scoring, selection, digest rendering, and ledger update."""
    run_now = now if now is not None else datetime.now(timezone.utc)
    if run_now.tzinfo is None:
        run_now = run_now.replace(tzinfo=timezone.utc)
    else:
        run_now = run_now.astimezone(timezone.utc)

    coverage_mode: Literal["warn", "error"] = (
        "error" if strict_coverage else profile.coverage.mode
    )
    coverage_warnings = validate_coverage(sources, profile, mode=coverage_mode)

    eligible, processed = prepare_candidates(
        candidates,
        ledger,
        run_now,
        profile,
        minimum_score=minimum_score,
        legacy_mode=legacy_mode,
    )

    cap = profile.limits.max_results if max_results is None else min(profile.limits.max_results, max_results)
    selected = select_diverse(eligible, profile, limit=cap)
    selected, message = fit_digest_to_limit(selected, sources, run_now, profile)

    validate_digest(message, max_chars=profile.limits.max_digest_chars)

    selected_models = tuple(_to_selected_job(job) for job in selected)
    source_models = tuple(
        attempt for raw in sources if (attempt := _to_source_attempt(raw)) is not None
    )
    digest_hash = hashlib.sha256(message.encode("utf-8")).hexdigest()

    artifact = DigestArtifact(
        generated_at=run_now.isoformat(),
        message=message,
        selected_urls=tuple(job["url"] for job in selected),
        selected_jobs=selected_models,
        sources=source_models,
        coverage_warnings=tuple(coverage_warnings),
        digest_hash=digest_hash,
    )

    if commit_ledger:
        update_ledger(
            ledger,
            processed,
            selected,
            run_now,
            selected_status=selected_status,
        )

    return PipelineRunResult(
        artifact=artifact,
        eligible=tuple(eligible),
        processed=tuple(processed),
        selected=tuple(selected),
        coverage_warnings=tuple(coverage_warnings),
    )
