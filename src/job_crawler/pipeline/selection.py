"""Profile-driven diversity selection across tracks, countries, and employers."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any

from job_crawler.models.profile import CandidateProfile
from job_crawler.pipeline.normalize import employer_key, normalize_job_country

_MAX_RANK_NODES = 20_000


def _deadline_sort_key(job: Mapping[str, Any]) -> str:
    raw = job.get("deadline")
    if raw is None:
        return "9999"
    if isinstance(raw, (datetime, date)):
        return raw.isoformat()
    return str(raw) or "9999"


def _has_capacitated_matching(
    adj: list[tuple[str, ...]],
    cap_of: dict[str, int],
    target: int,
) -> bool:
    """Return True iff a capacitated bipartite matching of size >= target exists."""
    if target <= 0:
        return True
    if len(adj) < target:
        return False

    assigned: dict[str, list[int]] = {}
    matched = 0

    def augment(left: int, visited: set[str]) -> bool:
        for right in adj[left]:
            if right in visited:
                continue
            cap = cap_of.get(right, 0)
            if cap <= 0:
                continue
            visited.add(right)
            holders = assigned.setdefault(right, [])
            if len(holders) < cap:
                holders.append(left)
                return True
            for idx, prev_left in enumerate(holders):
                if augment(prev_left, visited):
                    holders[idx] = left
                    return True
        return False

    for left in range(len(adj)):
        if matched + (len(adj) - left) < target:
            return False
        if augment(left, set()):
            matched += 1
            if matched >= target:
                return True
    return matched >= target


def _maximize_track_representation(
    ordered: list[dict[str, Any]],
    track_ids: list[str],
    *,
    effective_limit: int,
    max_per_country: int,
    max_per_employer: int,
    primary_set: set[str],
    profile: CandidateProfile,
) -> list[dict[str, Any]]:
    """Prove exact max track coverage under all caps, then optimize rank among max-track sets."""
    rank_of: dict[str, int] = {job["url"]: idx for idx, job in enumerate(ordered)}
    country_of: dict[str, str] = {
        job["url"]: normalize_job_country(job.get("country"), default="EU") for job in ordered
    }
    employer_of: dict[str, str] = {
        job["url"]: employer_key(job, profile) for job in ordered
    }

    # Keep the highest-ranked candidate for EVERY distinct (country, employer) pair per track
    # so no feasible cap-satisfying combination is ever discarded.
    pools: list[list[dict[str, Any]]] = []
    for track_id in track_ids:
        seen_pairs: set[tuple[str, str]] = set()
        pool: list[dict[str, Any]] = []
        for job in ordered:
            if job["lane"] != track_id:
                continue
            url = job["url"]
            pair = (country_of[url], employer_of[url])
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            pool.append(job)
        if pool:
            pools.append(pool)

    if not pools or effective_limit <= 0:
        return []

    pool_countries: list[frozenset[str]] = [
        frozenset(country_of[job["url"]] for job in pool) for pool in pools
    ]
    pool_employers: list[frozenset[str]] = [
        frozenset(employer_of[job["url"]] for job in pool) for pool in pools
    ]

    max_possible_k = min(len(pools), effective_limit)

    def _feasible_state(
        remaining_indices: tuple[int, ...],
        country_counts: Counter[str],
        employer_counts: Counter[str],
        needed: int,
    ) -> tuple[
        list[tuple[int, list[dict[str, Any]]]],
        set[str],
        set[str],
    ] | None:
        feasible: list[tuple[int, list[dict[str, Any]]]] = []
        country_adj: list[tuple[str, ...]] = []
        employer_adj: list[tuple[str, ...]] = []
        active_countries: set[str] = set()
        active_employers: set[str] = set()

        for pool_idx in remaining_indices:
            opts = [
                job
                for job in pools[pool_idx]
                if country_counts[country_of[job["url"]]] < max_per_country
                and employer_counts[employer_of[job["url"]]] < max_per_employer
            ]
            if not opts:
                continue
            feasible.append((pool_idx, opts))
            track_c = tuple(dict.fromkeys(country_of[job["url"]] for job in opts))
            track_e = tuple(dict.fromkeys(employer_of[job["url"]] for job in opts))
            country_adj.append(track_c)
            employer_adj.append(track_e)
            active_countries.update(track_c)
            active_employers.update(track_e)

        if len(feasible) < needed:
            return None

        rem_country_caps = {
            c: max_per_country - country_counts[c] for c in active_countries
        }
        if sum(rem_country_caps.values()) < needed:
            return None
        if not _has_capacitated_matching(country_adj, rem_country_caps, needed):
            return None

        rem_employer_caps = {
            e: max_per_employer - employer_counts[e] for e in active_employers
        }
        if sum(rem_employer_caps.values()) < needed:
            return None
        if not _has_capacitated_matching(employer_adj, rem_employer_caps, needed):
            return None

        return feasible, active_countries, active_employers

    # Phase 1: Prove exact maximum track count using Dynamic MRV + Bipartite Matching Bounds
    # + Failed-State Memoization + LCV option ordering.
    def _find_feasible(target_k: int) -> list[dict[str, Any]] | None:
        country_counts: Counter[str] = Counter()
        employer_counts: Counter[str] = Counter()
        current: list[dict[str, Any]] = []
        failed_states: set[
            tuple[
                tuple[int, ...],
                int,
                tuple[tuple[str, int], ...],
                tuple[tuple[str, int], ...],
            ]
        ] = set()

        def dfs(remaining: tuple[int, ...]) -> list[dict[str, Any]] | None:
            needed = target_k - len(current)
            if needed == 0:
                return list(current)
            if len(remaining) < needed:
                return None

            # Key failed states by remaining tracks, picks needed, and ALL consumed capacity
            # relevant to those tracks — including exhausted resources — before recomputing bounds.
            relevant_countries: set[str] = set()
            relevant_employers: set[str] = set()
            for pool_idx in remaining:
                relevant_countries.update(pool_countries[pool_idx])
                relevant_employers.update(pool_employers[pool_idx])
            c_sig = tuple(
                sorted((c, country_counts[c]) for c in relevant_countries if country_counts[c] > 0)
            )
            e_sig = tuple(
                sorted((e, employer_counts[e]) for e in relevant_employers if employer_counts[e] > 0)
            )
            memo_key = (remaining, needed, c_sig, e_sig)
            if memo_key in failed_states:
                return None

            state = _feasible_state(remaining, country_counts, employer_counts, needed)
            if state is None:
                failed_states.add(memo_key)
                return None
            feasible, _, _ = state

            # Dynamic MRV: pick the track with fewest currently-feasible options.
            best_pos = min(range(len(feasible)), key=lambda i: len(feasible[i][1]))
            _, chosen_opts = feasible[best_pos]
            next_remaining = tuple(
                pool_idx for i, (pool_idx, _) in enumerate(feasible) if i != best_pos
            )

            # LCV ordering: prefer options that contend least with tight caps of other tracks.
            if len(chosen_opts) > 1 and next_remaining:
                other_c: Counter[str] = Counter()
                other_e: Counter[str] = Counter()
                for i, (_, opts) in enumerate(feasible):
                    if i == best_pos:
                        continue
                    for c in {country_of[j["url"]] for j in opts}:
                        other_c[c] += 1
                    for e in {employer_of[j["url"]] for j in opts}:
                        other_e[e] += 1

                def lcv_key(job: dict[str, Any]) -> tuple[int, int]:
                    url = job["url"]
                    c = country_of[url]
                    e = employer_of[url]
                    c_pressure = other_c[c] if (max_per_country - country_counts[c]) == 1 else 0
                    e_pressure = other_e[e] if (max_per_employer - employer_counts[e]) == 1 else 0
                    return (c_pressure + e_pressure, rank_of[url])

                ordered_opts = sorted(chosen_opts, key=lcv_key)
            else:
                ordered_opts = chosen_opts

            for job in ordered_opts:
                url = job["url"]
                c = country_of[url]
                e = employer_of[url]
                country_counts[c] += 1
                employer_counts[e] += 1
                current.append(job)
                found = dfs(next_remaining)
                if found is not None:
                    return found
                current.pop()
                country_counts[c] -= 1
                employer_counts[e] -= 1

            if len(next_remaining) >= needed:
                found = dfs(next_remaining)
                if found is not None:
                    return found

            failed_states.add(memo_key)
            return None

        return dfs(tuple(range(len(pools))))

    witness: list[dict[str, Any]] = []
    for target_k in range(max_possible_k, 0, -1):
        found = _find_feasible(target_k)
        if found is not None:
            witness = found
            break

    if not witness:
        return []

    max_k = len(witness)

    def solution_key(picks: list[dict[str, Any]]) -> tuple[int, int, int, int]:
        count = len(picks)
        primary_hits = sum(1 for j in picks if country_of[j["url"]] in primary_set)
        score_sum = sum(int(j["score"]) for j in picks)
        rank_sum = sum(rank_of[j["url"]] for j in picks)
        return (count, primary_hits, score_sum, -rank_sum)

    # Phase 2: Bounded branch-and-bound optimization strictly among `max_k`-track solutions.
    best_picks: list[dict[str, Any]] = list(witness)
    best_key: tuple[int, int, int, int] = solution_key(best_picks)

    country_counts: Counter[str] = Counter()
    employer_counts: Counter[str] = Counter()
    current: list[dict[str, Any]] = []
    nodes = 0

    def optimize(
        remaining: tuple[int, ...],
        cur_primary: int,
        cur_score: int,
        cur_rank_sum: int,
    ) -> None:
        nonlocal best_picks, best_key, nodes
        if nodes >= _MAX_RANK_NODES:
            return
        nodes += 1

        needed = max_k - len(current)
        if needed == 0:
            key = (max_k, cur_primary, cur_score, -cur_rank_sum)
            if key > best_key:
                best_key = key
                best_picks = list(current)
            return

        state = _feasible_state(remaining, country_counts, employer_counts, needed)
        if state is None:
            return
        feasible, _, _ = state

        # Admissible upper bound on remaining primary hits and score sum.
        max_primaries = sorted(
            (1 if any(country_of[j["url"]] in primary_set for j in opts) else 0 for _, opts in feasible),
            reverse=True,
        )
        upper_primary = cur_primary + sum(max_primaries[:needed])
        if upper_primary < best_key[1]:
            return
        if upper_primary == best_key[1]:
            max_scores = sorted(
                (max(int(j["score"]) for j in opts) for _, opts in feasible),
                reverse=True,
            )
            if cur_score + sum(max_scores[:needed]) < best_key[2]:
                return

        best_pos = min(range(len(feasible)), key=lambda i: len(feasible[i][1]))
        _, chosen_opts = feasible[best_pos]
        next_remaining = tuple(
            pool_idx for i, (pool_idx, _) in enumerate(feasible) if i != best_pos
        )

        for job in chosen_opts:
            url = job["url"]
            c = country_of[url]
            e = employer_of[url]
            country_counts[c] += 1
            employer_counts[e] += 1
            current.append(job)
            optimize(
                next_remaining,
                cur_primary + (1 if c in primary_set else 0),
                cur_score + int(job["score"]),
                cur_rank_sum + rank_of[url],
            )
            current.pop()
            country_counts[c] -= 1
            employer_counts[e] -= 1

        if len(next_remaining) >= needed:
            optimize(next_remaining, cur_primary, cur_score, cur_rank_sum)

    optimize(tuple(range(len(pools))), 0, 0, 0)
    return best_picks


def select_diverse(
    candidates: Sequence[Mapping[str, Any]],
    profile: CandidateProfile,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Select up to `limit` candidates balancing tracks, primary countries, and employer caps."""
    effective_limit = profile.limits.max_results if limit is None else limit
    if effective_limit <= 0:
        return []

    max_per_country = profile.limits.max_per_country
    max_per_employer = profile.limits.max_per_employer
    primary_countries = profile.geography.primary_countries
    primary_set = set(primary_countries)

    def job_country(job: Mapping[str, Any]) -> str:
        return normalize_job_country(job.get("country"), default="EU")

    # Deduplicate by URL and sort deterministically (primary markets first, then score).
    deduped: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    sorted_raw = sorted(
        candidates,
        key=lambda job: (
            job_country(job) not in primary_set,
            -job["score"],
            _deadline_sort_key(job),
            job["url"],
        ),
    )
    for job in sorted_raw:
        item = job if isinstance(job, dict) else dict(job)
        if item["url"] not in seen_urls:
            seen_urls.add(item["url"])
            deduped.append(item)

    selected: list[dict[str, Any]] = []
    selected_urls: set[str] = set()
    country_counts: Counter[str] = Counter()
    employer_counts: Counter[str] = Counter()

    def can_add(job: Mapping[str, Any]) -> bool:
        employer = employer_key(job, profile)
        return (
            country_counts[job_country(job)] < max_per_country
            and employer_counts[employer] < max_per_employer
        )

    def add(job: dict[str, Any]) -> None:
        selected.append(job)
        selected_urls.add(job["url"])
        country_counts[job_country(job)] += 1
        employer_counts[employer_key(job, profile)] += 1

    # Pass 1: maximize configured track representation within result, country, and employer caps.
    track_picks = _maximize_track_representation(
        deduped,
        [track.id for track in profile.tracks],
        effective_limit=effective_limit,
        max_per_country=max_per_country,
        max_per_employer=max_per_employer,
        primary_set=primary_set,
        profile=profile,
    )
    for job in track_picks:
        add(job)

    # Pass 2: ensure every primary country is represented if eligible matches fit.
    for country in primary_countries:
        if len(selected) >= effective_limit:
            break
        if not country_counts[country]:
            match = next(
                (
                    job
                    for job in deduped
                    if job_country(job) == country
                    and job["url"] not in selected_urls
                    and can_add(job)
                ),
                None,
            )
            if match is not None:
                add(match)

    # Pass 3: fill remaining slots by rank within caps.
    for job in deduped:
        if len(selected) >= effective_limit:
            break
        if job["url"] not in selected_urls and can_add(job):
            add(job)

    selected.sort(key=lambda item: (-item["score"], _deadline_sort_key(item), item["url"]))
    return selected
