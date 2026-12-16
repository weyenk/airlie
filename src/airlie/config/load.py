"""Load airlie.yaml, deep-merge airlie.local.yaml, resolve paths, validate."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from airlie.config.schema import TOPOLOGY_KINDS, AirlieConfig

log = logging.getLogger(__name__)

DEFAULT_CONFIG = "airlie.yaml"
DEFAULT_LOCAL = "airlie.local.yaml"


class ConfigError(RuntimeError):
    """A configuration problem the user must fix; the message names the offending key path."""


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


# what PyYAML quotes in a message: a repr(), so a quote inside it is escaped with a backslash
_QUOTED = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
_ESCAPE = r"\\(?:[abtnvfre'\"\\]|x[0-9a-f]{2}|u[0-9a-f]{4}|U[0-9a-f]{8})"  # one character, as repr writes it
_IDS = (  # PyYAML's token ids, which its parser messages quote ("expected ',', but found '<block end>'")
    "directive|document start|document end|stream start|stream end|block sequence start|block mapping start"
    "|block end|alias|anchor|tag|scalar"
)
# the quotes safe to keep: one character, one escaped character ('\t'), or one of PyYAML's '<token id>'
_FIXED = re.compile(rf".?|{_ESCAPE}|<(?:{_IDS})>")


def _at(mark: Any) -> str:
    return f"line {mark.line + 1}, column {mark.column + 1}"


def _yaml_problem(e: yaml.YAMLError) -> str:
    """Where and what, never the source text. PyYAML's own str(e) quotes the offending lines, and its messages
    quote what they choke on (an alias, an anchor, a tag): a token may be any of them. Of the quotes only one
    character (a tab shows as '\\t') and PyYAML's own '<token id>' are kept. Places are 1-based integers: the
    problem's line and column (a reader error has a character instead) and, if it differs, where it opened."""
    mark, opened = getattr(e, "problem_mark", None), getattr(e, "context_mark", None)
    offset = getattr(e, "position", None)
    where = ""
    if mark is not None:
        where = f" at {_at(mark)}"
    elif isinstance(offset, int):
        where = f" at character {offset + 1}"
    said = (getattr(e, "context", None), getattr(e, "problem", None) or getattr(e, "reason", None))
    what = ", ".join(str(s) for s in said if s)
    what = _QUOTED.sub(lambda q: q[0] if _FIXED.fullmatch(q[0][1:-1]) else "'…'", what)
    since = ""
    if opened is not None and (mark is None or _at(opened) != _at(mark)):
        since = f" (opened at {_at(opened)})"
    return f"not valid YAML{where}" + (f": {what}" if what else "") + since


def _read_yaml(path: Path) -> dict[str, Any]:
    # outside the try below: a UnicodeDecodeError is a ValueError too, and has nothing to do with tags
    text = path.read_text()
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: {_yaml_problem(e)}") from None
    except (ValueError, KeyError, IndexError, AttributeError, TypeError) as e:
        # an explicit tag (!!int, !!float, !!bool ...) on a value it does not fit raises from its constructor,
        # outside YAMLError, and that message quotes the value (lower-cased for float and bool): name only the
        # type of the error
        raise ConfigError(
            f"{path}: not valid YAML: a value's explicit tag (!!int, !!float, !!bool …) does not fit it "
            f"({type(e).__name__})"
        ) from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def _read_yaml_with_includes(path: Path, _seen: frozenset[Path] | None = None) -> dict[str, Any]:
    """Load a mapping: resolve `includes:` first (relative to this file), then merge other keys on top.
    Cycles and missing includes are ConfigErrors. Data paths resolve against the root config directory in
    `load_config`, not the including file."""
    resolved = path.resolve()
    seen = _seen or frozenset()
    if resolved in seen:
        chain = " -> ".join(str(p) for p in (*seen, resolved))
        raise ConfigError(f"{path}: includes: cycle {chain}")
    seen = seen | {resolved}
    raw = _read_yaml(path)
    includes = raw.get("includes")
    merged: dict[str, Any] = {}
    if includes is not None:
        if not isinstance(includes, list) or not all(isinstance(i, str) for i in includes):
            raise ConfigError(f"{path}: includes must be a list of paths")
        for inc in includes:
            if any(c in inc for c in "*?["):
                matches = [m for m in sorted(path.parent.glob(inc)) if m.is_file()]
                if not matches:
                    raise ConfigError(f"{path}: includes: nothing matches {inc}")
            else:
                inc_path = (path.parent / inc).resolve()
                if not inc_path.is_file():
                    raise ConfigError(f"{path}: includes: file not found: {inc}")
                matches = [inc_path]
            for match in matches:
                merged = deep_merge(merged, _read_yaml_with_includes(match.resolve(), seen))
    body = {k: v for k, v in raw.items() if k != "includes"}
    return deep_merge(merged, body)


REMOVED = {
    "story.tests_role": "removed on 2026-10-16: one coder (story.build_role) now writes a layer's tests and "
    "its code; delete story.tests_role from your config",
    "story.mutation_timeout_s": "removed on 2026-10-19: airlie no longer runs a story's mutation gate "
    "(mutation testing runs in the repository's CI, on each PR); delete story.mutation_timeout_s from your "
    "config",
    "story.tester_role": "removed on 2026-10-24: the architect writes every layer's tests as code in the "
    "layer's package (docs/superpowers/specs/2026-10-24-planning-line-design.md); delete story.tester_role "
    "from your config",
    "story.lint_round_steps": "removed on 2026-10-24: there is no tester to send on a lint round; the "
    "architect gets lint it cannot fix as a finding with the rest of the package check's, and writes the "
    "package again; delete story.lint_round_steps from your config",
}
"""Keys a config may still carry from an older airlie, and what to tell its owner instead of "Extra inputs are
not permitted"."""


def _format_validation_error(e: ValidationError) -> str:
    lines = []
    for err in e.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "<root>"
        # a REMOVED key is no field, so an error at it is always extra_forbidden: the test is not mutated
        removed = REMOVED.get(loc) if err["type"] == "extra_forbidden" else None  # pragma: no mutate
        lines.append(f"{loc}: {removed or err['msg']}")
    return "config invalid:\n  " + "\n  ".join(lines)


def find_config(start: Path | None = None) -> Path:
    """Walk up from `start` (default cwd) until airlie.yaml is found; AIRLIE_CONFIG overrides."""
    env = os.environ.get("AIRLIE_CONFIG")
    if env:
        return Path(env).expanduser().resolve()
    cur = (start or Path.cwd()).resolve()
    for d in (cur, *cur.parents):
        if (d / DEFAULT_CONFIG).is_file():
            return d / DEFAULT_CONFIG
    raise ConfigError(
        f"no {DEFAULT_CONFIG} found in {cur} or its parents (set AIRLIE_CONFIG to point at one)"
    )


def profile_chain(profiles: dict[str, Any], name: str) -> list[str]:
    """`name` followed by its `extends` parents, nearest first; ConfigError on a cycle or a missing parent."""
    chain: list[str] = []
    cur: str | None = name
    while cur is not None:
        if cur in chain:
            raise ConfigError(f"topology.profiles.{chain[0]}.extends: cycle {' -> '.join([*chain, cur])}")
        if cur not in profiles:
            where = f"topology.profiles.{chain[-1]}.extends" if chain else "topology.profiles"
            raise ConfigError(f"{where} names '{cur}', which is not a profile ({sorted(profiles)})")
        if not isinstance(profiles[cur], dict):
            raise ConfigError(f"topology.profiles.{cur} must be a mapping")
        chain.append(cur)
        parent = profiles[cur].get("extends")
        cur = str(parent) if parent is not None else None
    return chain


def resolve_profile(profiles: dict[str, Any], name: str) -> dict[str, Any]:
    """The profile `name` with its `extends` chain merged parent-first; `extends` itself is dropped."""
    merged: dict[str, Any] = {}
    for p in reversed(profile_chain(profiles, name)):
        body = {k: v for k, v in profiles[p].items() if k != "extends"}
        merged = deep_merge(merged, body)
    return merged


def apply_profile(data: dict[str, Any], kind: str | None) -> dict[str, Any]:
    """Select `kind` (or the file's own topology.kind) and merge its profile, if one is declared."""
    raw_topo = data.get("topology")
    topo: dict[str, Any] = dict(raw_topo) if isinstance(raw_topo, dict) else {}
    file_kind = str(topo.get("kind", "teams"))
    selected = kind or file_kind
    raw_profiles = topo.get("profiles")
    profiles: dict[str, Any] = dict(raw_profiles) if isinstance(raw_profiles, dict) else {}
    if selected not in TOPOLOGY_KINDS and selected not in profiles:
        raise ConfigError(
            f"unknown topology '{selected}'; use one of {', '.join(TOPOLOGY_KINDS)}"
            + (f" or a profile ({', '.join(sorted(profiles))})" if profiles else "")
        )
    out = dict(data)
    effective = selected
    if selected in profiles:
        body = resolve_profile(profiles, selected)
        out = deep_merge(out, body)
        if selected not in TOPOLOGY_KINDS:
            # a named variant: its own topology.kind, else the nearest kind-named profile it extends,
            # else the file's kind
            raw_body_topo = body.get("topology")
            body_topo: dict[str, Any] = dict(raw_body_topo) if isinstance(raw_body_topo, dict) else {}
            inherited = next((n for n in profile_chain(profiles, selected) if n in TOPOLOGY_KINDS), file_kind)
            effective = str(body_topo.get("kind", inherited))
    if effective not in TOPOLOGY_KINDS:
        raise ConfigError(
            f"topology.profiles.{selected}.topology.kind '{effective}' is unknown; "
            f"use one of {', '.join(TOPOLOGY_KINDS)}"
        )
    out["topology"] = {**(out.get("topology") or {}), "kind": effective}
    return out


_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_engine_env(data: dict[str, Any]) -> None:
    """Replace `${VAR}` in each engine's base_url and api_key with the environment's value. An unset variable
    is a ConfigError for base_url (there is no endpoint without it) and no key for api_key."""
    engines = data.get("engines")
    if not isinstance(engines, dict):
        return
    for name, spec in engines.items():
        if not isinstance(spec, dict):
            continue
        for field in ("base_url", "api_key"):
            value = spec.get(field)
            if not isinstance(value, str):
                continue
            missing: list[str] = []

            def sub(m: re.Match[str], missing: list[str] = missing) -> str:
                got = os.environ.get(m[1])
                if got is None:
                    missing.append(m[1])
                return got or ""

            expanded = _ENV_REF.sub(sub, value)
            if field == "api_key":
                spec[field] = expanded or None
            elif missing:
                raise ConfigError(f"engines.{name}.{field}: environment variable {missing[0]} is not set")
            else:
                spec[field] = expanded


def _fold_chat_personas(data: dict[str, Any]) -> None:
    """`chat.personas` became `chat.agents`. A deployed box still carrying the old key would otherwise fail
    to start — the config is extra="forbid", so an unknown key is fatal — so the old name is read as the
    agents it named. A config naming both keeps `agents`, which is the newer intent. Remove this once no
    deployment carries the old key: it is the only reason the old name is still accepted."""
    chat = data.get("chat")
    if not isinstance(chat, dict) or "personas" not in chat:
        return
    old = chat.pop("personas")
    if "agents" not in chat:
        chat["agents"] = old
    log.warning(
        "config: chat.personas is now chat.agents; the value was read as agents. "
        "Rename the key in your config."
    )


def load_config(
    path: Path | None = None, local_path: Path | None = None, *, topology: str | None = None
) -> AirlieConfig:
    """Parse + validate. `local_path` defaults to `airlie.local.yaml` beside `path`; `topology` picks the
    profile (default: the file's own topology.kind)."""
    path = (path or find_config()).resolve()
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    data = _read_yaml_with_includes(path)
    local = local_path if local_path is not None else path.with_name(DEFAULT_LOCAL)
    if local.is_file():
        data = deep_merge(data, _read_yaml(local))
    data = apply_profile(data, topology)
    _expand_engine_env(data)
    models = data.get("models")
    if isinstance(models, dict) and "generalist" in models:
        raise ConfigError(
            "config invalid:\n  models.generalist: renamed to architect; replace the key with architect"
        )
    _fold_chat_personas(data)
    try:
        cfg = AirlieConfig.model_validate(data)
    except ValidationError as e:
        # from None: the chained error carries input_value, which can be a token under a mistyped key
        raise ConfigError(_format_validation_error(e)) from None
    cfg.source_path = path
    base = path.parent
    for role in cfg.roles.values():
        role.prompt = (base / role.prompt.expanduser()).resolve()
        if role.skills is not None:
            role.skills = (base / role.skills.expanduser()).resolve()
        if role.knowledge is not None:
            role.knowledge = (base / role.knowledge.expanduser()).resolve()
    cfg.observability.state_dir = cfg.observability.state_dir.expanduser()
    if cfg.story.repo is not None:
        cfg.story.repo = (base / cfg.story.repo.expanduser()).resolve()
    cfg.story.repos_root = (base / cfg.story.repos_root.expanduser()).resolve()
    cfg.chat.superpowers.path = (base / cfg.chat.superpowers.path.expanduser()).resolve()
    if cfg.lts.controller.adapter_path is not None:
        cfg.lts.controller.adapter_path = (base / cfg.lts.controller.adapter_path.expanduser()).resolve()
    for repo in cfg.bridge.allowed_repos:
        repo.path = (base / repo.path.expanduser()).resolve()  # an absolute path stays itself under `base /`
    if cfg.update.feed.path is not None:
        cfg.update.feed.path = str((base / Path(cfg.update.feed.path).expanduser()).resolve())
    problems = cfg.validate_references()
    if problems:
        raise ConfigError("config invalid:\n  " + "\n  ".join(problems))
    return cfg


def profile_configs(cfg: AirlieConfig) -> dict[str, AirlieConfig]:
    """Every declared profile, loaded from the same source file (empty when the config has no file)."""
    if cfg.source_path is None:
        return {}
    return {name: load_config(cfg.source_path, topology=name) for name in cfg.topology.profiles}
