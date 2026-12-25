"""Rules for the AI client's own shell, which this server does not see.

They make the client ask the user before a command changes infrastructure, and refuse to decide approvals. They match
commands as agents normally write them. They stop mistakes, not a program that hides what it does.
"""

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from platform_agent import EXECUTABLE
from platform_agent.clients import ClientError, back_up, config_path
from platform_agent.config import write_private

Decision = Literal["ask", "deny"]

# The first words of commands that change something, or that run code of the project outside the sandbox.
_TERRAFORM = (
    "plan", "apply", "destroy", "import", "refresh", "taint", "untaint", "force-unlock", "console",
    "state rm", "state mv", "state push", "state replace-provider", "workspace delete",
)  # fmt: skip
_ASK: dict[str, tuple[str, ...]] = {
    "terraform": _TERRAFORM,
    "tofu": _TERRAFORM,
    "kubectl": (
        "apply", "create", "delete", "edit", "patch", "replace", "scale", "autoscale", "set", "drain",
        "cordon", "uncordon", "taint", "label", "annotate", "expose", "run", "exec", "debug", "cp",
        "rollout restart", "rollout undo", "rollout pause", "rollout resume",
    ),
    "helm": ("install", "upgrade", "uninstall", "delete", "rollback"),
    "docker": ("build", "push"),
    "docker buildx": ("build", "bake"),
    "docker compose": ("build", "up", "run"),
    "ansible-playbook": (),
    "ansible": (),
}  # fmt: skip
# Cloud CLIs put the verb after the service.
_CLOUD_VERBS: dict[str, tuple[str, ...]] = {
    "aws": (
        "create-", "delete-", "put-", "update-", "modify-", "run-", "start-", "stop-", "terminate-", "reboot-",
        "attach-", "detach-", "associate-", "disassociate-", "authorize-", "revoke-", "register-", "deregister-",
        "deploy", "s3 rm", "s3 cp", "s3 mv", "s3 sync", "s3 rb", "s3 mb",
    ),
    "gcloud": ("create", "delete", "update", "deploy", "set-", "add-", "remove-", "patch", "start", "stop", "reset"),
    "az": ("create", "delete", "update", "set", "start", "stop", "restart", "add", "remove", "purge", "invoke"),
}  # fmt: skip
# Decisions of the user. The commands refuse an agent too, but it should not even try.
_DENY = ("approve", "deny", "sandbox", "terraform-env add", "runbook add", "guard remove")

ASK_REASON = "This changes infrastructure or runs project code outside Forge's sandbox and history."
DENY_REASON = "Only the user decides this, in their own terminal. Give them the command instead."


@dataclass(frozen=True)
class Change:
    path: Path
    before: str | None
    after: str | None
    """None means that the file is removed."""


def decide(command: str) -> Decision | None:
    """Judge a shell command. Used by clients that ask a program instead of keeping rules."""
    if re.search(rf"\bplatform-agent[\"']?\s+({'|'.join(map(re.escape, _DENY))})\b", command):
        return "deny"
    for part in re.split(r"&&|\|\||[;|&\n()`]", command):
        for program, verbs in {**_ASK, **_CLOUD_VERBS}.items():
            match = re.search(rf"(?:^|[\s/\"']){re.escape(program)}(?=[\s\"']|$)(.*)", part)
            # A verb of a cloud CLI is often only the start of a word, as in delete-bucket.
            end = "" if program in _CLOUD_VERBS else r"(?=[\s\"']|$)"
            if match and (not verbs or re.search(rf"\s({'|'.join(map(re.escape, verbs))}){end}", match[1])):
                return "ask"
    return None


def answer_hook(text: str) -> str:
    """Answer the preToolUse hook of Copilot. Empty output means that its normal rules decide."""
    try:
        event = json.loads(text)
        arguments = event.get("tool_input", event.get("toolArgs")) or {}
        arguments = json.loads(arguments) if isinstance(arguments, str) else arguments
        decision = decide(str(arguments.get("command", "")))
    except (ValueError, AttributeError):
        return ""
    if decision is None:
        return ""
    reason = DENY_REASON if decision == "deny" else ASK_REASON
    return json.dumps({"permissionDecision": decision, "permissionDecisionReason": reason})


def plan_change(client: str, remove: bool = False) -> Change:
    """What would be written, so that the user can see it first."""
    path, edit = _TARGETS[client]
    target = path().resolve()
    before = target.read_text(encoding="utf-8") if target.exists() else None
    try:
        after = edit(before or "", remove)
    except (ValueError, AttributeError, TypeError) as error:
        raise ClientError(f"{target} could not be edited ({error}). Nothing was changed.") from error
    return Change(target, before, after)


def save_change(change: Change) -> Path | None:
    """Write a change that the user has seen. Returns the backup, if there was a file."""
    now = change.path.read_text(encoding="utf-8") if change.path.exists() else None
    if now != change.before:
        raise ClientError(f"{change.path} was changed meanwhile. Run the command again.")
    change.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = back_up(change.path)
    if change.after is None:
        change.path.unlink(missing_ok=True)
    else:
        write_private(change.path, change.after)
    return backup


def claude_rules() -> dict[str, list[str]]:
    ask = [f"Bash({program} {verb} *)" for program, verbs in _ASK.items() for verb in verbs]
    ask += [f"Bash({program} *)" for program, verbs in _ASK.items() if not verbs]
    # With options first, as in kubectl -n shop delete.
    ask += [
        f"Bash({program} -* {verb}*)" for program in ("terraform", "tofu", "kubectl", "helm") for verb in _ASK[program]
    ]
    ask += [
        f"Bash({program} * {verb}*)" for program, verbs in _CLOUD_VERBS.items() for verb in verbs if " " not in verb
    ]
    ask += [f"Bash({program} {verb} *)" for program, verbs in _CLOUD_VERBS.items() for verb in verbs if " " in verb]
    return {"ask": ask, "deny": [f"Bash(*platform-agent {command}*)" for command in _DENY]}


def _claude(text: str, remove: bool) -> str:
    settings: dict[str, Any] = json.loads(text) if text.strip() else {}
    permissions = settings.setdefault("permissions", {})
    for kind, rules in claude_rules().items():
        kept = [rule for rule in permissions.get(kind, []) if rule not in rules]
        permissions[kind] = kept if remove else kept + rules
        if not permissions[kind]:
            del permissions[kind]
    if not permissions:
        del settings["permissions"]
    return json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


def _codex(_: str, remove: bool) -> str | None:
    if remove:
        return None
    lines = ["# Written by: platform-agent guard add codex", ""]
    for program, verbs in _ASK.items():
        words = [verb for verb in verbs if " " not in verb]
        patterns: list[list[Any]] = [[*program.split(), *([words] if words else [])]]
        patterns += [[*program.split(), *verb.split()] for verb in verbs if " " in verb]
        lines += [_codex_rule(pattern, "prompt", ASK_REASON) for pattern in patterns]
    for command in _DENY:
        names = ["platform-agent", ".venv/bin/platform-agent", EXECUTABLE]
        lines.append(_codex_rule([names, *command.split()], "forbidden", DENY_REASON))
    return "\n".join(lines) + "\n"


def _codex_rule(pattern: list[Any], decision: str, reason: str) -> str:
    # JSON strings and lists are also valid in the language of these files.
    fields = {"pattern": pattern, "decision": decision, "justification": reason}
    return f"prefix_rule({', '.join(f'{name} = {json.dumps(value)}' for name, value in fields.items())})"


def _copilot(_: str, remove: bool) -> str | None:
    if remove:
        return None
    hook = {"type": "command", "exec": EXECUTABLE, "args": ["guard", "hook"], "matcher": "bash", "timeoutSec": 10}
    return json.dumps({"version": 1, "hooks": {"preToolUse": [hook]}}, indent=2) + "\n"


def _claude_settings() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"


_TARGETS: dict[str, tuple[Callable[[], Path], Callable[[str, bool], str | None]]] = {
    "claude": (_claude_settings, _claude),
    "codex": (lambda: config_path("codex").parent / "rules" / "forge.rules", _codex),
    "copilot": (lambda: config_path("copilot").parent / "hooks" / "forge.json", _copilot),
}
