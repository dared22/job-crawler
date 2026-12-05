"""Copy-pasteable cron and macOS launchd schedule snippet generators.

This module only generates text snippets; it NEVER modifies user crontabs or
~/Library/LaunchAgents.
"""

from __future__ import annotations

import itertools
import plistlib
import shlex
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from job_crawler.config.paths import AppPaths, resolve_paths

ScheduleFormat = Literal["cron", "launchd"]

DEFAULT_CRON_EXPRESSION = "0 9 * * 1"
DEFAULT_LAUNCHD_LABEL = "com.pashasjobagent.job-crawler"

_MAX_LAUNCHD_INTERVALS = 200


def _validate_safe_string(value: str, field_name: str) -> str:
    if not value:
        raise ValueError(f"{field_name} must not be empty")
    for ch in value:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            raise ValueError(f"{field_name} must not contain control characters or newlines")
    return value


def resolve_job_crawler_binary(explicit_binary: Path | str | None = None) -> str:
    """Resolve the path to the job-crawler executable without mutating system state."""
    if explicit_binary is not None:
        raw = _validate_safe_string(str(explicit_binary).strip(), "binary")
        if raw.startswith("~") or (("/" in raw or "\\" in raw) and not Path(raw).is_absolute()):
            raw = str(Path(raw).expanduser().resolve())
        return raw

    discovered = shutil.which("job-crawler")
    if discovered:
        return _validate_safe_string(str(Path(discovered).resolve()), "binary")

    venv_candidate = Path(sys.executable).parent / "job-crawler"
    if venv_candidate.exists():
        return _validate_safe_string(str(venv_candidate.resolve()), "binary")

    return "job-crawler"


def _is_ascii_digits(text: str) -> bool:
    return bool(text) and text.isascii() and text.isdigit()


def _parse_cron_field(
    raw: str,
    *,
    name: str,
    minimum: int,
    maximum: int,
    normalize_sunday: bool = False,
) -> tuple[int, ...] | None:
    """Parse a single cron field into sorted integer values, or None for bare '*'."""
    field = raw.strip()
    if not field:
        raise ValueError(f"cron {name} field is empty")
    if field == "*":
        return None

    values: set[int] = set()
    for part in field.split(","):
        if not part:
            raise ValueError(f"invalid cron {name} field: {raw!r}")
        if "/" in part:
            pieces = part.split("/")
            if len(pieces) != 2 or not _is_ascii_digits(pieces[1]):
                raise ValueError(f"invalid cron {name} step: {part!r}")
            step = int(pieces[1])
            if step <= 0:
                raise ValueError(f"cron {name} step must be positive: {part!r}")
            base = pieces[0]
        else:
            step = 1
            base = part

        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            bounds = base.split("-")
            if (
                len(bounds) != 2
                or not _is_ascii_digits(bounds[0])
                or not _is_ascii_digits(bounds[1])
            ):
                raise ValueError(f"invalid cron {name} range: {base!r}")
            start, end = int(bounds[0]), int(bounds[1])
            if start > end or start < minimum or end > maximum:
                raise ValueError(
                    f"cron {name} range {start}-{end} out of bounds [{minimum}, {maximum}]"
                )
        elif _is_ascii_digits(base):
            val = int(base)
            if val < minimum or val > maximum:
                raise ValueError(
                    f"cron {name} value {val} out of bounds [{minimum}, {maximum}]"
                )
            start = val
            end = maximum if "/" in part else val
        else:
            raise ValueError(f"invalid cron {name} token: {part!r}")

        for num in range(start, end + 1, step):
            values.add(0 if (normalize_sunday and num == 7) else num)

    if not values:
        raise ValueError(f"cron {name} field produced no values: {raw!r}")
    return tuple(sorted(values))


def _validate_cron_expression(
    cron_expression: str,
) -> tuple[
    str,
    tuple[int, ...] | None,
    tuple[int, ...] | None,
    tuple[int, ...] | None,
    tuple[int, ...] | None,
    tuple[int, ...] | None,
]:
    """Validate a 5-field cron expression and return normalized expression + parsed fields."""
    cleaned = _validate_safe_string(cron_expression.strip(), "cron_expression")
    fields = cleaned.split()
    if len(fields) != 5:
        raise ValueError(
            f"cron_expression must have exactly 5 fields (min hour dom month dow), got {len(fields)}"
        )

    minutes = _parse_cron_field(fields[0], name="minute", minimum=0, maximum=59)
    hours = _parse_cron_field(fields[1], name="hour", minimum=0, maximum=23)
    days = _parse_cron_field(fields[2], name="day", minimum=1, maximum=31)
    months = _parse_cron_field(fields[3], name="month", minimum=1, maximum=12)
    weekdays = _parse_cron_field(
        fields[4],
        name="weekday",
        minimum=0,
        maximum=7,
        normalize_sunday=True,
    )
    return " ".join(fields), minutes, hours, days, months, weekdays


def _cron_to_launchd_intervals(cron_expression: str) -> list[dict[str, int]]:
    """Convert a validated 5-field cron expression into launchd StartCalendarInterval entries."""
    normalized_expr, minutes, hours, days, months, weekdays = _validate_cron_expression(
        cron_expression
    )

    def _expand(
        fixed_specs: list[tuple[str, tuple[int, ...] | None]],
    ) -> list[dict[str, int]]:
        active = [(key, vals) for key, vals in fixed_specs if vals is not None]
        if not active:
            return [{}]
        total = 1
        for _, vals in active:
            total *= len(vals)
            if total > _MAX_LAUNCHD_INTERVALS:
                raise ValueError(
                    f"cron expression {normalized_expr!r} expands to too many launchd intervals "
                    f"(limit {_MAX_LAUNCHD_INTERVALS})"
                )
        keys = [key for key, _ in active]
        result: list[dict[str, int]] = []
        for combo in itertools.product(*(vals for _, vals in active)):
            result.append(dict(zip(keys, combo, strict=True)))
        return result

    # Standard cron treats specifying both day-of-month and day-of-week as OR.
    if days is not None and weekdays is not None:
        by_day = _expand(
            [("Month", months), ("Day", days), ("Hour", hours), ("Minute", minutes)]
        )
        by_weekday = _expand(
            [("Month", months), ("Weekday", weekdays), ("Hour", hours), ("Minute", minutes)]
        )
        intervals = by_day + by_weekday
        if len(intervals) > _MAX_LAUNCHD_INTERVALS:
            raise ValueError(
                f"cron expression {normalized_expr!r} expands to too many launchd intervals "
                f"(limit {_MAX_LAUNCHD_INTERVALS})"
            )
    else:
        intervals = _expand(
            [
                ("Month", months),
                ("Day", days),
                ("Weekday", weekdays),
                ("Hour", hours),
                ("Minute", minutes),
            ]
        )

    return intervals


def _resolve_optional_path(raw: Path | str, field_name: str) -> Path:
    text = _validate_safe_string(str(raw).strip(), field_name)
    return Path(text).expanduser().resolve()


def _resolve_schedule_inputs(
    *,
    paths: AppPaths | None = None,
    config_dir: Path | str | None = None,
    state_dir: Path | str | None = None,
    binary: Path | str | None = None,
    log_file: Path | str | None = None,
    extra_args: Sequence[str] = (),
) -> tuple[str, Path, Path, Path, tuple[str, ...]]:
    resolved_config_arg = (
        _resolve_optional_path(config_dir, "config_dir")
        if config_dir is not None
        else None
    )
    resolved_state_arg = (
        _resolve_optional_path(state_dir, "state_dir")
        if state_dir is not None
        else None
    )
    base_paths = paths or resolve_paths(
        config_dir=resolved_config_arg,
        state_dir=resolved_state_arg,
    )
    resolved_config = (
        resolved_config_arg
        if resolved_config_arg is not None
        else base_paths.config_dir.expanduser().resolve()
    )
    resolved_state = (
        resolved_state_arg
        if resolved_state_arg is not None
        else base_paths.state_dir.expanduser().resolve()
    )
    resolved_log = (
        _resolve_optional_path(log_file, "log_file")
        if log_file is not None
        else (resolved_state / "job-crawler.log")
    )
    resolved_binary = resolve_job_crawler_binary(binary)

    _validate_safe_string(str(resolved_config), "config_dir")
    _validate_safe_string(str(resolved_state), "state_dir")
    _validate_safe_string(str(resolved_log), "log_file")

    validated_extra = tuple(
        _validate_safe_string(str(arg), "extra_args") for arg in extra_args
    )
    return resolved_binary, resolved_config, resolved_state, resolved_log, validated_extra


def _escape_cron_percent(command: str) -> str:
    """Escape '%' as '\\%' because cron interprets unescaped '%' as newline."""
    return command.replace("%", r"\%")


def generate_cron_snippet(
    *,
    paths: AppPaths | None = None,
    config_dir: Path | str | None = None,
    state_dir: Path | str | None = None,
    binary: Path | str | None = None,
    cron_expression: str = DEFAULT_CRON_EXPRESSION,
    log_file: Path | str | None = None,
    extra_args: Sequence[str] = (),
) -> str:
    """Generate a copy-pasteable crontab snippet without modifying user crontabs."""
    normalized_expr, *_ = _validate_cron_expression(cron_expression)
    resolved_binary, resolved_config, resolved_state, resolved_log, validated_extra = (
        _resolve_schedule_inputs(
            paths=paths,
            config_dir=config_dir,
            state_dir=state_dir,
            binary=binary,
            log_file=log_file,
            extra_args=extra_args,
        )
    )

    argv = [
        resolved_binary,
        "--config-dir",
        str(resolved_config),
        "--state-dir",
        str(resolved_state),
        "run",
        *validated_extra,
    ]
    quoted_command = " ".join(shlex.quote(arg) for arg in argv)
    quoted_log_dir = shlex.quote(str(resolved_log.parent))
    quoted_log = shlex.quote(str(resolved_log))
    full_command = _escape_cron_percent(
        f"mkdir -p {quoted_log_dir} && {quoted_command} >> {quoted_log} 2>&1"
    )

    return (
        "# PashasJobAgent scheduled run — paste into `crontab -e`\n"
        f"{normalized_expr} {full_command}\n"
    )


def generate_launchd_plist(
    *,
    paths: AppPaths | None = None,
    config_dir: Path | str | None = None,
    state_dir: Path | str | None = None,
    binary: Path | str | None = None,
    cron_expression: str = DEFAULT_CRON_EXPRESSION,
    log_file: Path | str | None = None,
    error_log_file: Path | str | None = None,
    label: str = DEFAULT_LAUNCHD_LABEL,
    extra_args: Sequence[str] = (),
) -> str:
    """Generate a copy-pasteable macOS launchd .plist XML snippet without writing to ~/Library/LaunchAgents."""
    intervals = _cron_to_launchd_intervals(cron_expression)
    cleaned_label = _validate_safe_string(label.strip(), "label")

    resolved_binary, resolved_config, resolved_state, resolved_log, validated_extra = (
        _resolve_schedule_inputs(
            paths=paths,
            config_dir=config_dir,
            state_dir=state_dir,
            binary=binary,
            log_file=log_file,
            extra_args=extra_args,
        )
    )
    resolved_error_log = (
        _resolve_optional_path(error_log_file, "error_log_file")
        if error_log_file is not None
        else resolved_log
    )
    _validate_safe_string(str(resolved_error_log), "error_log_file")

    program_arguments = [
        resolved_binary,
        "--config-dir",
        str(resolved_config),
        "--state-dir",
        str(resolved_state),
        "run",
        *validated_extra,
    ]

    calendar_value: Any = intervals[0] if len(intervals) == 1 else intervals

    plist_payload: dict[str, Any] = {
        "Label": cleaned_label,
        "ProgramArguments": program_arguments,
        "StartCalendarInterval": calendar_value,
        "StandardOutPath": str(resolved_log),
        "StandardErrorPath": str(resolved_error_log),
        "RunAtLoad": False,
    }
    return plistlib.dumps(plist_payload, fmt=plistlib.FMT_XML, sort_keys=False).decode(
        "utf-8"
    )


def generate_schedule_snippet(
    schedule_format: ScheduleFormat,
    *,
    paths: AppPaths | None = None,
    config_dir: Path | str | None = None,
    state_dir: Path | str | None = None,
    binary: Path | str | None = None,
    cron_expression: str = DEFAULT_CRON_EXPRESSION,
    log_file: Path | str | None = None,
    label: str = DEFAULT_LAUNCHD_LABEL,
    extra_args: Sequence[str] = (),
) -> str:
    """Generate either a cron or macOS launchd snippet for recurring runs."""
    if schedule_format == "cron":
        return generate_cron_snippet(
            paths=paths,
            config_dir=config_dir,
            state_dir=state_dir,
            binary=binary,
            cron_expression=cron_expression,
            log_file=log_file,
            extra_args=extra_args,
        )
    if schedule_format == "launchd":
        return generate_launchd_plist(
            paths=paths,
            config_dir=config_dir,
            state_dir=state_dir,
            binary=binary,
            cron_expression=cron_expression,
            log_file=log_file,
            label=label,
            extra_args=extra_args,
        )
    raise ValueError(f"unsupported schedule format: {schedule_format!r} (expected 'cron' or 'launchd')")
