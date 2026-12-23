"""hookconfig — the one configuration file shared by every hook in this package.

Each hook enforces somebody's working rules, and those rules carry local vocabulary: where task records live,
which shorthand the operator types, which files are off limits, what the refusal should say. All of it lives in
one TOML file so the hook code stays generic. Every key has a built-in default (the values below, mirrored and
explained in `agent-hooks.example.toml`); a file only needs the keys it changes.

Lookup order: the path in $AGENT_HOOKS_CONFIG, then $XDG_CONFIG_HOME/agent-hooks/config.toml
(~/.config/agent-hooks/config.toml), then the built-in defaults. A file that cannot be parsed, or that names an
unknown section or key or gives a value of the wrong type, raises ConfigError; each hook turns that into its
documented failure mode (fail open for guards) with the reason logged.
"""
from __future__ import annotations

import copy
import os
import tomllib

ENV_VAR = "AGENT_HOOKS_CONFIG"
PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ConfigError(Exception):
    """The configuration file is missing, unparseable or does not match the schema."""


DEFAULTS: dict[str, dict] = {
    "general": {
        "home": "",                 # "" = $HOME; used to expand ~, $HOME and ${HOME} in payload paths
        "state_dir": "",            # "" = $XDG_STATE_HOME/agent-hooks (~/.local/state/agent-hooks)
        "error_log": True,          # append internal hook errors to <state_dir>/errors.jsonl
    },
    "task_continue": {
        "control_dir": ".agent",    # workspace folder that holds the record lanes
        "lanes": ["tasks", "fixes"],
        "extra_lane_dirs": [],      # absolute lane directories searched from every workspace
        "record_basename_pattern": r"\d{6}-[A-Za-z0-9][A-Za-z0-9._-]*\.md",
        "excluded_names": ["README.md", "index.md"],
        "checklist_headings": ["Task Checklist", "Fix Checklist", "Checklist"],
        "deferred_heading": "Deferred Issue Log",
        "open_answers": ["", "—", "-", "–", "pending", "open", "tbd", "awaiting"],
        "cover_markers": ["Parked", "Blocked", "Moved"],
        "exec_codes": [],           # operator shorthand that requests execution (leading or trailing)
        "continue_codes": [],       # operator shorthand that continues earlier work
        "stop_codes": [],           # operator shorthand that ends the turn (first word)
        "non_exec_codes": [],       # operator shorthand that marks a question or review
        "mark": "[task-continue]",
        "stall_limit": 3,
        "budget_seconds": 25.0,
        "rule_reference": "The owner's task request is the go-ahead for its whole requested scope.",
    },
    "report_std_guard": {
        "standard": "",             # "" disables the guard
        "markers": [],              # strings that occur only in the standard's text
        "exempt_prefixes": [],
        "report_dirs": ["report", "reports"],
        "doc_extensions": [".docx", ".dotx", ".doc", ".odt", ".ott", ".fodt", ".rtf"],
        "builder_pattern": r"(^|/)build-?report[^/]*$",
        "tool_pattern": r"(build-?report|report-check\.py)",
        "reason": ("Report or controlled-document work is blocked until this session has read the governing "
                   "standard {standard}. Read it now, including every section that applies to this job, then "
                   "repeat this call."),
    },
    "shell_rc_guard": {
        "protected": ["~/.zshrc", "~/.bashrc", "/etc/zsh/zshrc"],
        "reason": ("Shell rc files are not edited by AI tools; put aliases, functions and environment settings "
                   "in the include file your shell convention names."),
    },
    "walk_guard": {
        "guarded_roots": [],        # trees where an unbounded recursive walk is refused; [] disables
        "allowed_roots": [],        # subtrees that may be walked (find still needs -maxdepth)
        "allowed_patterns": [],     # regular expressions over resolved paths that may be walked
        "registry_file": "",        # optional file: one more allowed root per line
        "registry_min_depth": 2,    # path components below the guarded root a registry root needs
        "aliases": [],              # other spellings (symlinks) of the guarded roots
        "require_maxdepth_inside_allowed": True,
        "reason": "Scope the walk to an allowed root and bound find with -maxdepth; never lsof +D a guarded root.",
    },
    "idea_containment": {
        "watched_prefix": "",       # "" disables the reminder
        "text": "Before creating a new file here, check that it belongs in this tree and not elsewhere.",
    },
    "sign_gate": {
        "gate": [],                 # argv of the gate command; [] disables the hook. "{pkg}" = package root
        "classifier": [],           # optional argv; called with --classify-path FILE --scope ROOT
        "extensions": [".pdf", ".md", ".docx", ".html", ".htm", ".txt"],
        "deliverable_dirs": ["outbox", "report"],
        "project_marker": "",       # file that marks a project root at Stop; "" = any directory
        "state_dir": "",            # "" = <general.state_dir>/sign-gate
        "owner_kinds": ["unsigned", "widget", "underscore", "date-blank"],
        "gate_timeout_seconds": 150.0,
        "sign_hint": "Sign the owner field with your signing tool, then run the gate again.",
    },
    "fault_edit_check": {
        "receipts": "",             # "" = <general.state_dir>/fault-loop/receipts.jsonl
        "baseline": "",             # "" = <general.state_dir>/fault-loop/edit-baseline.json
        "occurrences": "",          # "" = <general.state_dir>/fault-loop/occurrences.jsonl
        "class_key_pattern": r"\bFC-\d{1,6}\b",
        "unreceipted_class": "FC-1",
        "receipt_max_age_hours": 4.0,
        "history_heading": "History",
        "author_line_pattern": r"^- (?:[^\x00-\x7f]\S* )?(?:\*\*)?Updated By:(?:\*\*)? (.*)$",
        "recall_hint": ("run your recall command for {path} from this session first (it writes the receipt), "
                        "then record the class key in the change"),
        "sets": [],                 # [[fault_edit_check.sets]] tables, see SET_KEYS
    },
}

SET_KEYS = {"name": str, "paths": list, "hook_configs": list, "rung": int, "history_only": bool}


def _check(section: str, key: str, value, default) -> None:
    if isinstance(default, bool):
        ok = isinstance(value, bool)
    elif isinstance(default, float):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    elif isinstance(default, int):
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif isinstance(default, list):
        ok = isinstance(value, list) and (key == "sets" or all(isinstance(v, str) for v in value))
    else:
        ok = isinstance(value, type(default))
    if not ok:
        raise ConfigError(f"[{section}] {key}: expected {type(default).__name__}, got {type(value).__name__}")


def _check_sets(sets: list) -> None:
    for i, entry in enumerate(sets):
        if not isinstance(entry, dict):
            raise ConfigError(f"[fault_edit_check] sets[{i}] is not a table")
        unknown = set(entry) - set(SET_KEYS)
        if unknown:
            raise ConfigError(f"[fault_edit_check] sets[{i}]: unknown key(s) {sorted(unknown)}")
        if not isinstance(entry.get("name"), str) or not entry["name"]:
            raise ConfigError(f"[fault_edit_check] sets[{i}]: name is required")
        for key, kind in SET_KEYS.items():
            if key in entry and (not isinstance(entry[key], kind) or (kind is int and isinstance(entry[key], bool))):
                raise ConfigError(f"[fault_edit_check] sets[{i}].{key}: expected {kind.__name__}")
        if entry.get("rung", 3) not in (2, 3):
            raise ConfigError(f"[fault_edit_check] sets[{i}].rung: 2 (block and detect) or 3 (detect only)")


def config_path() -> str | None:
    explicit = os.environ.get(ENV_VAR)
    if explicit:
        return explicit
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    candidate = os.path.join(base, "agent-hooks", "config.toml")
    return candidate if os.path.isfile(candidate) else None


def merge(data: dict) -> dict:
    config = copy.deepcopy(DEFAULTS)
    for section, values in data.items():
        if section not in DEFAULTS:
            raise ConfigError(f"unknown section [{section}]")
        if not isinstance(values, dict):
            raise ConfigError(f"[{section}] is not a table")
        for key, value in values.items():
            if key not in DEFAULTS[section]:
                raise ConfigError(f"[{section}] unknown key {key!r}")
            _check(section, key, value, DEFAULTS[section][key])
            config[section][key] = float(value) if isinstance(DEFAULTS[section][key], float) else value
    _check_sets(config["fault_edit_check"]["sets"])
    general = config["general"]
    general["home"] = general["home"] or os.environ.get("HOME") or os.path.expanduser("~")
    if not general["state_dir"]:
        base = os.environ.get("XDG_STATE_HOME") or os.path.join(general["home"], ".local", "state")
        general["state_dir"] = os.path.join(base, "agent-hooks")
    general["state_dir"] = expand(general["state_dir"], general["home"])
    return config


def load(path: str | None = None) -> dict:
    path = path or config_path()
    if not path:
        return merge({})
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except OSError as error:
        raise ConfigError(f"cannot read {path}: {error.strerror or error}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from error
    try:
        return merge(data)
    except ConfigError as error:
        raise ConfigError(f"{path}: {error}") from error


def expand(path: str, home: str) -> str:
    """Expand ~, $HOME, ${HOME} and {pkg} in a configured path."""
    path = path.replace("{pkg}", PACKAGE_ROOT)
    if path == "~" or path.startswith("~/"):
        return home + path[1:]
    for var in ("${HOME}", "$HOME"):
        if path.startswith(var):
            return home + path[len(var):]
    return path
