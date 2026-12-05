"""Validated YAML loading and atomic saving for profile.yaml and sources.yaml."""

from __future__ import annotations

import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import yaml

from job_crawler.models.profile import CandidateProfile
from job_crawler.models.source import SourcesConfig


class ConfigError(ValueError):
    """Raised when a YAML configuration file is missing, malformed, or invalid."""


# YAML 1.2.2 Core Schema scalar patterns (Section 10.3.2).
_YAML12_NULL_RE = re.compile(r"^(?:~|null|Null|NULL|)$")
_YAML12_BOOL_RE = re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$")
_YAML12_INT_RE = re.compile(r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$")
_YAML12_FLOAT_RE = re.compile(
    r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
    r"|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
)


class _YAML12SafeLoader(yaml.SafeLoader):
    """SafeLoader implementing YAML 1.2.2 Core Schema scalar resolution and tags."""

    def construct_scalar(self, node: yaml.Node) -> Any:
        return yaml.constructor.BaseConstructor.construct_scalar(self, node)

    def construct_mapping(self, node: yaml.Node, deep: bool = False) -> dict[Any, Any]:
        if not isinstance(node, yaml.MappingNode):
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"expected a mapping node, but found {node.id}",
                node.start_mark,
            )
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                hash(key)
            except TypeError as exc:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "found unhashable key",
                    key_node.start_mark,
                ) from exc
            if key in mapping:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "found duplicate key",
                    key_node.start_mark,
                )
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping

    def compose_scalar_node(self, anchor: str | None) -> yaml.ScalarNode:
        event = self.get_event()
        tag = event.tag
        if tag == "!":
            # YAML 1.2 non-specific '!' tag forces scalar to string without implicit resolution.
            tag = self.DEFAULT_SCALAR_TAG
        elif tag is None:
            tag = self.resolve(yaml.ScalarNode, event.value, event.implicit)
        node = yaml.ScalarNode(
            tag,
            event.value,
            event.start_mark,
            event.end_mark,
            style=event.style,
        )
        if anchor is not None:
            self.anchors[anchor] = node
        return node

    def construct_yaml_null(self, node: yaml.ScalarNode) -> None:
        value = self.construct_scalar(node).strip()
        if not _YAML12_NULL_RE.match(value):
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"invalid YAML 1.2 null value: {value!r}",
                node.start_mark,
            )
        return None

    def construct_yaml_bool(self, node: yaml.ScalarNode) -> bool:
        value = self.construct_scalar(node).strip()
        if not _YAML12_BOOL_RE.match(value):
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"invalid YAML 1.2 boolean value: {value!r}",
                node.start_mark,
            )
        return value.lower() == "true"

    def construct_yaml_int(self, node: yaml.ScalarNode) -> int:
        value = self.construct_scalar(node).strip()
        if not _YAML12_INT_RE.match(value):
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"invalid YAML 1.2 integer value: {value!r}",
                node.start_mark,
            )
        sign = 1
        if value.startswith("+"):
            value = value[1:]
        elif value.startswith("-"):
            sign = -1
            value = value[1:]
        try:
            if value.startswith("0o"):
                return sign * int(value[2:], 8)
            if value.startswith("0x"):
                return sign * int(value[2:], 16)
            return sign * int(value, 10)
        except ValueError as exc:
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"invalid YAML 1.2 integer value: {exc}",
                node.start_mark,
            ) from exc

    def construct_yaml_float(self, node: yaml.ScalarNode) -> float:
        value = self.construct_scalar(node).strip()
        if not _YAML12_FLOAT_RE.match(value):
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"invalid YAML 1.2 float value: {value!r}",
                node.start_mark,
            )
        lowered = value.lower()
        if lowered == ".nan":
            return math.nan
        if lowered in {".inf", "+.inf"}:
            return math.inf
        if lowered == "-.inf":
            return -math.inf
        try:
            return float(value)
        except ValueError as exc:
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"invalid YAML 1.2 float value: {exc}",
                node.start_mark,
            ) from exc


class _YAML12SafeDumper(yaml.SafeDumper):
    """SafeDumper matching _YAML12SafeLoader implicit scalar resolvers."""


def _configure_yaml12_resolvers(
    cls: type[yaml.SafeLoader] | type[yaml.SafeDumper],
) -> None:
    cls.yaml_implicit_resolvers = {}
    cls.add_implicit_resolver(
        "tag:yaml.org,2002:null", _YAML12_NULL_RE, ["~", "n", "N", ""]
    )
    cls.add_implicit_resolver("tag:yaml.org,2002:bool", _YAML12_BOOL_RE, list("tTfF"))
    # Register int before float so plain integers resolve to int while float handles decimals/exponents.
    cls.add_implicit_resolver(
        "tag:yaml.org,2002:int", _YAML12_INT_RE, list("-+0123456789")
    )
    cls.add_implicit_resolver(
        "tag:yaml.org,2002:float", _YAML12_FLOAT_RE, list("-+.0123456789")
    )


# Restrict constructors strictly to YAML 1.2 Core Schema tags (disallowing !!timestamp, etc.).
_YAML12SafeLoader.yaml_constructors = {
    "tag:yaml.org,2002:null": _YAML12SafeLoader.construct_yaml_null,
    "tag:yaml.org,2002:bool": _YAML12SafeLoader.construct_yaml_bool,
    "tag:yaml.org,2002:int": _YAML12SafeLoader.construct_yaml_int,
    "tag:yaml.org,2002:float": _YAML12SafeLoader.construct_yaml_float,
    "tag:yaml.org,2002:str": yaml.SafeLoader.construct_yaml_str,
    "tag:yaml.org,2002:seq": yaml.SafeLoader.construct_yaml_seq,
    "tag:yaml.org,2002:map": yaml.SafeLoader.construct_yaml_map,
    None: yaml.SafeLoader.construct_undefined,
}
_YAML12SafeLoader.yaml_multi_constructors = {}
_configure_yaml12_resolvers(_YAML12SafeLoader)
_configure_yaml12_resolvers(_YAML12SafeDumper)


def _load_yaml_mapping(path: Path, label: str) -> dict[str, Any]:
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"{label} not found at {path}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"failed to parse {label} at {path}: {exc}") from exc

    try:
        raw = yaml.load(content, Loader=_YAML12SafeLoader)
    except yaml.YAMLError as exc:
        raise ConfigError(f"failed to parse {label} at {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(f"{label} at {path} must be a YAML mapping")
    return raw


def _atomic_write_yaml(path: Path, data: dict[str, Any]) -> Path:
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    resolved_parent = parent.resolve()
    target_path = resolved_parent / path.name

    rendered = yaml.dump(
        data,
        Dumper=_YAML12SafeDumper,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=resolved_parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
    return path


def load_profile(path: Path) -> CandidateProfile:
    """Load and validate CandidateProfile from profile.yaml."""
    raw = _load_yaml_mapping(path, "profile.yaml")
    try:
        return CandidateProfile.model_validate(raw)
    except Exception as exc:
        raise ConfigError(f"invalid profile.yaml at {path}: {exc}") from exc


def save_profile(profile: CandidateProfile, path: Path) -> Path:
    """Atomically write CandidateProfile to profile.yaml."""
    return _atomic_write_yaml(path, profile.model_dump(mode="json", exclude_none=True))


def load_sources(path: Path) -> SourcesConfig:
    """Load and validate SourcesConfig from sources.yaml."""
    raw = _load_yaml_mapping(path, "sources.yaml")
    try:
        return SourcesConfig.model_validate(raw)
    except Exception as exc:
        raise ConfigError(f"invalid sources.yaml at {path}: {exc}") from exc


def save_sources(sources: SourcesConfig, path: Path) -> Path:
    """Atomically write SourcesConfig to sources.yaml."""
    return _atomic_write_yaml(path, sources.model_dump(mode="json", exclude_none=True))
