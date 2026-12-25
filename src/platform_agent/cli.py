"""The platform-agent command."""

import argparse
import difflib
import getpass
import os
import re
import shlex
import shutil
import sys
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from platform_agent import COMMAND, __version__, clients, guard, sandbox
from platform_agent.clients import CLIENTS, LABELS, ClientError
from platform_agent.config import Config, ConfigError, Source, load_config, save_config, write_private
from platform_agent.doctor import diagnose, render
from platform_agent.knowledge import (
    CUSTOM_RUNBOOKS,
    KNOWLEDGE_ROOT,
    RUNBOOK_SKELETON,
    KnowledgeError,
    custom_files,
    masked_lines,
    review_runbook,
)
from platform_agent.memory.activity import Activity, summarize_activity
from platform_agent.memory.ledger import Ledger, LedgerError
from platform_agent.security.approvals import Approval, ApprovalError, Approvals
from platform_agent.security.workspace import WorkspaceError, check_approvable
from platform_agent.tools import prometheus, splunk
from platform_agent.tools.install import InstallError, available, install_tool
from platform_agent.tools.report import ToolError
from platform_agent.tools.telemetry import Endpoint, read_credential

# Set by AI clients in the shells they start. This stops accidents. It cannot stop a determined program.
_AGENT_VARIABLES = (
    "AI_AGENT",
    "CLAUDECODE",
    "CODEX_SANDBOX",
    "CODEX_THREAD_ID",
    "CODEX_CI",
    "COPILOT_CLI",
    "GEMINI_CLI",
)


_HEADERS = ("---", "+++")


def main(argv: Sequence[str] | None = None) -> int:
    os.umask(0o077)
    arguments = _parser().parse_args(argv)
    try:
        return int(arguments.run(arguments) or 0)
    except (ApprovalError, ClientError, ConfigError, KnowledgeError, LedgerError, WorkspaceError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Running the same command again is safe.", file=sys.stderr)
        return 130


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="platform-agent", description="Forge, an AI platform engineering agent")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(required=True, metavar="command")

    setup = commands.add_parser("setup", help="configure the agent (safe to run again)")
    setup.add_argument("--yes", action="store_true", help="ask nothing, and do only what the options say")
    setup.add_argument("--workspace", action="append", default=[], metavar="PATH")
    setup.add_argument("--client", action="append", default=[], choices=CLIENTS)
    setup.add_argument("--tools", action="store_true", help="also install the programs that the agent uses")
    setup.set_defaults(run=_setup)

    commands.add_parser("serve", help="run the MCP server on stdio").set_defaults(run=_serve)

    doctor = commands.add_parser("doctor", help="check the installation")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(run=_doctor)

    workspace = commands.add_parser("workspace", help="approve directories the agent may work in")
    actions = workspace.add_subparsers(required=True, metavar="action")
    actions.add_parser("list").set_defaults(run=_workspace_list)
    for name, handler in (("add", _workspace_add), ("remove", _workspace_remove)):
        action = actions.add_parser(name)
        action.add_argument("path")
        action.set_defaults(run=handler)

    client = commands.add_parser("client", help="connect AI clients")
    actions = client.add_subparsers(required=True, metavar="action")
    add = actions.add_parser("add")
    add.add_argument("client", choices=CLIENTS)
    add.add_argument("--replace", action="store_true", help="overwrite an entry that points elsewhere")
    add.set_defaults(run=_client_add)
    show = actions.add_parser("show", help="print the configuration for any other MCP client")
    show.set_defaults(run=_client_show)

    rules = commands.add_parser("guard", help="make an AI client ask before commands that change infrastructure")
    actions = rules.add_subparsers(required=True, metavar="action")
    for name, text in (("add", "show the rules and add them"), ("remove", "remove them")):
        action = actions.add_parser(name, help=text)
        action.add_argument("client", choices=CLIENTS)
        action.add_argument("--yes", action="store_true", help="do not ask")
        action.set_defaults(run=_guard, remove=name == "remove")
    actions.add_parser("hook", help="used by Copilot, not by people").set_defaults(run=_guard_hook)

    isolation = commands.add_parser("sandbox", help="isolation of programs that run code of your projects")
    isolation.add_argument("state", nargs="?", choices=("on", "off"), help="without it, show the current state")
    isolation.set_defaults(run=_sandbox)

    approve = commands.add_parser("approve", help="review and approve one request from the agent")
    approve.add_argument("approval_id")
    approve.set_defaults(run=_approve_request)
    deny = commands.add_parser("deny", help="deny one request from the agent")
    deny.add_argument("approval_id")
    deny.set_defaults(run=_deny_request)
    commands.add_parser("approvals", help="list requests that wait for you").set_defaults(run=_approvals)

    tools = commands.add_parser("tools", help="install the programs the agent uses")
    actions = tools.add_subparsers(required=True, metavar="action")
    install = actions.add_parser("install", help="official releases, with pinned versions and checksums")
    install.add_argument("names", nargs="*", metavar="NAME", help=f"any of: {', '.join(available())}. Default: all")
    install.set_defaults(run=_tools_install)

    variables = commands.add_parser("terraform-env", help="choose extra variables that Terraform plans may see")
    actions = variables.add_subparsers(required=True, metavar="action")
    actions.add_parser("list").set_defaults(run=_terraform_env_list)
    for name, handler in (("add", _terraform_env_add), ("remove", _terraform_env_remove)):
        action = actions.add_parser(name)
        action.add_argument("name", help="the exact name, such as CLOUDFLARE_API_TOKEN")
        action.set_defaults(run=handler)

    source = commands.add_parser("source", help="connect Prometheus and Splunk, for reading only")
    actions = source.add_subparsers(required=True, metavar="action")
    actions.add_parser("list").set_defaults(run=_source_list)
    add = actions.add_parser("add", help="check a source and save it. Asks for the credential if one is needed.")
    add.add_argument("name", help="how you and the agent will call it, such as prod-metrics")
    add.add_argument("--type", required=True, choices=("prometheus", "splunk"))
    add.add_argument("--url", required=True, help="for Splunk the management address, usually port 8089")
    add.add_argument("--auth", choices=("none", "bearer", "basic"), help="default: bearer for Splunk, else none")
    add.add_argument("--token-env", metavar="VARIABLE", help="read the credential from this variable instead")
    add.add_argument("--ca-file", type=Path, help="certificate authority, if it is not a public one")
    add.add_argument("--replace", action="store_true", help="overwrite a source with the same name")
    add.set_defaults(run=_source_add)
    login = actions.add_parser("login", help="set a new credential")
    login.add_argument("name")
    login.set_defaults(run=_source_login)
    remove = actions.add_parser("remove", help="forget a source and its credential")
    remove.add_argument("name")
    remove.set_defaults(run=_source_remove)

    runbook = commands.add_parser("runbook", help="manage runbooks about your own systems and incidents")
    actions = runbook.add_subparsers(required=True, metavar="action")
    actions.add_parser("list", help="show them, and what needs fixing").set_defaults(run=_runbook_list)
    new = actions.add_parser("new", help="create one to fill in")
    new.add_argument("name", help="such as checkout-queue-backlog")
    new.set_defaults(run=_runbook_new)
    add = actions.add_parser("add", help="review a finished draft and add it")
    add.add_argument("file", type=Path)
    add.add_argument("--replace", action="store_true", help="overwrite the runbook with the same name")
    add.set_defaults(run=_runbook_add)

    memory = commands.add_parser("memory", help="inspect or delete recorded operations")
    actions = memory.add_subparsers(required=True, metavar="action")
    listing = actions.add_parser("list")
    listing.add_argument("--limit", type=int, default=20)
    listing.set_defaults(run=_memory_list)
    show = actions.add_parser("show")
    show.add_argument("operation_id")
    show.set_defaults(run=_memory_show)
    delete = actions.add_parser("delete")
    delete.add_argument("operation_id")
    delete.add_argument("--yes", action="store_true")
    delete.set_defaults(run=_memory_delete)
    stats = actions.add_parser("stats", help="summarise what the agent did, how long it took and what failed")
    stats.add_argument("--days", type=_days, default=30)
    stats.add_argument("--json", action="store_true")
    stats.set_defaults(run=_memory_stats)
    retention = actions.add_parser("retention", help="show or set how long operations are kept")
    retention.add_argument("days", nargs="?", metavar="DAYS|forever")
    retention.add_argument("--yes", action="store_true")
    retention.set_defaults(run=_memory_retention)
    return parser


def _serve(_: argparse.Namespace) -> None:
    from platform_agent.server import build_server

    build_server(load_config()).run("stdio")


def _doctor(arguments: argparse.Namespace) -> int:
    report = diagnose()
    print(report.model_dump_json(indent=2) if arguments.json else render(report))
    return 0 if report.healthy else 1


def _setup(arguments: argparse.Namespace) -> int:
    interactive = not arguments.yes and sys.stdin.isatty()
    config = load_config()
    save_config(config)
    print(f"Agent data: {config.data_dir}\n")

    workspaces = list(arguments.workspace)
    if interactive and not workspaces:
        print("The agent only works in directories you approve.")
        if config.workspaces:
            print("Already approved: " + ", ".join(map(str, config.workspaces)))
        if answer := input("Project directory to approve (Enter to skip): ").strip():
            workspaces.append(answer)
    failed = False
    for path in workspaces:
        failed |= not _attempt(partial(_approve, path))

    chosen = list(arguments.client)
    if interactive and not chosen:
        print("\nWhich AI clients should use the agent?")
        chosen = [c for c in CLIENTS if input(f"  {LABELS[c]} [y/N]: ").strip().lower() in ("y", "yes")]
    for client in chosen:
        configured = _attempt(partial(_configure, client, False))
        failed |= not configured
        if interactive and configured:
            print(
                "  This agent cannot see the client's own shell. Rules can make the client ask you before commands "
                f"such as terraform apply.\n  To read them all first: {COMMAND} guard add {client}"
            )
            if input("  Add these rules? [y/N]: ").strip().lower() in ("y", "yes"):
                failed |= not _attempt(partial(_change_rules, client, False, True, show=False))
    if not chosen:
        print("\nNo client was changed. For any MCP client, use this configuration:")
        print(clients.generic_config())

    if not arguments.tools and interactive:
        print("\nThe checks use programs such as Terraform, Ansible and Trivy. Your own installations are used first.")
        question = "Download the others now, about 1 GB, only into the agent's directory? [y/N]: "
        arguments.tools = input(question).strip().lower() in ("y", "yes")
    if arguments.tools:
        failed |= bool(_tools_install(argparse.Namespace(names=[])))

    report = diagnose()
    print(f"\n{render(report)}")
    print('\nRestart your AI client, then ask: "Use Forge and list its skills."')
    return 1 if failed or not report.healthy else 0


def _attempt(step: Callable[[], int | None]) -> bool:
    """Run one setup step. A failure is reported, and the remaining steps still run."""
    try:
        return not step()
    except (ClientError, WorkspaceError, OSError) as error:
        print(f"  Problem: {error}")
        return False


def _approve(path: str) -> None:
    config = load_config()
    workspace = check_approvable(str(Path(path).expanduser().absolute()), config.data_dir)
    if workspace not in config.workspaces:
        save_config(config.model_copy(update={"workspaces": [*config.workspaces, workspace]}))
    print(f"Approved workspace: {workspace}")


def _workspace_add(arguments: argparse.Namespace) -> None:
    _approve(arguments.path)


def _workspace_remove(arguments: argparse.Namespace) -> None:
    config = load_config()
    workspace = Path(arguments.path).expanduser().resolve()
    if workspace not in config.workspaces:
        raise WorkspaceError(f"{workspace} is not in the list of approved workspaces.")
    save_config(config.model_copy(update={"workspaces": [w for w in config.workspaces if w != workspace]}))
    print(f"Removed: {workspace}")


def _workspace_list(_: argparse.Namespace) -> None:
    workspaces = load_config().workspaces
    print("\n".join(map(str, workspaces)) if workspaces else "No approved workspaces.")


def _client_add(arguments: argparse.Namespace) -> int:
    return _configure(arguments.client, arguments.replace)


def _client_show(_: argparse.Namespace) -> None:
    print(clients.generic_config())


def _configure(client: str, replace: bool) -> int:
    outcome = clients.configure(client, replace)
    if outcome.status == "conflict":
        print(
            f"{LABELS[client]}: {outcome.path} already has a different platform-agent entry. "
            f"To overwrite it: {COMMAND} client add {client} --replace"
        )
        return 1
    print(f"{LABELS[client]}: {outcome.status} in {outcome.path}")
    if outcome.backup:
        print(f"  Backup: {outcome.backup}")
    return 0


def _guard(arguments: argparse.Namespace) -> int:
    if arguments.remove and (reason := _nobody_there()):
        raise ClientError(f"Only a person can remove the rules, in their own terminal ({reason}).")
    return _change_rules(arguments.client, arguments.remove, arguments.yes)


def _change_rules(client: str, remove: bool, sure: bool, show: bool = True) -> int:
    change = guard.plan_change(client, remove)
    if change.after == change.before:
        print(f"{LABELS[client]}: nothing to change in {change.path}")
        return 0
    if show:
        before, after = (change.before or "").splitlines(), (change.after or "").splitlines()
        difference = difflib.unified_diff(before, after, lineterm="", n=1)
        print(f"\n{change.path}")
        print("\n".join(line for line in difference if line[:3] not in _HEADERS))
    if not sure and input("Write this? [y/N]: ").strip().lower() not in ("y", "yes"):
        print("Nothing was changed.")
        return 0
    backup = guard.save_change(change)
    print(f"{LABELS[client]}: {'removed from' if remove else 'saved in'} {change.path}. Restart it to use them.")
    if backup:
        print(f"  Backup: {backup}")
    return 0


def _guard_hook(_: argparse.Namespace) -> None:
    print(guard.answer_hook(sys.stdin.read()), end="")


def _sandbox(arguments: argparse.Namespace) -> int:
    config = load_config()
    if arguments.state is None:
        reason = sandbox.problem()
        print(f"The sandbox is {'on' if config.sandbox else 'off'}, and {reason or 'works on this machine'}.")
        return int(config.sandbox and reason is not None)
    wanted = arguments.state == "on"
    if not wanted and config.sandbox:
        if reason := _nobody_there():
            raise ConfigError(f"Only a person can turn off the sandbox, in their own terminal ({reason}).")
        print(
            "Without it, checking or planning a project gives its code everything you can do on this machine: "
            "read your keys, change your files, and use Docker."
        )
        if input("Turn it off? [y/N]: ").strip().lower() not in ("y", "yes"):
            print("Nothing was changed.")
            return 1
    save_config(config.model_copy(update={"sandbox": wanted}))
    print(f"The sandbox is {arguments.state}.")
    return 0


def _approvals(_: argparse.Namespace) -> None:
    pending = Approvals(load_config().db_path).pending()
    for approval in pending:
        print(f"{approval.approval_id}  {approval.risk}  {visible(approval.environment)}  {visible(approval.action)}")
    if not pending:
        print("Nothing is waiting for approval.")


def _approve_request(arguments: argparse.Namespace) -> int:
    approvals, approval = _review(arguments.approval_id)
    print(f"\nApproval is valid for one hour and covers only this action in {visible(approval.environment)}.")
    typed = input(f"To approve, type the environment name ({visible(approval.environment)}): ").strip()
    if typed != approval.environment:
        print("Not approved. Nothing was changed.")
        return 1
    decided = approvals.decide(approval.approval_id, "approved", getpass.getuser())
    if decided.run_by == "server":
        print(f"\nApproved until {decided.valid_until}. Tell the agent to continue: its server runs this.")
        print("If the files changed after this request, the agent has to ask again.")
        return 0
    print(f"\nApproved until {decided.valid_until}. Now run this yourself:\n\n  {visible(decided.command)}\n")
    installed = load_config().tools_dir / "bin"
    words = decided.command.split()
    if missing := [n for n in words if not shutil.which(n) and "/" not in n and shutil.which(n, path=str(installed))]:
        print(f"{missing[0]} is not on the PATH of this terminal, only in the agent's directory. First run:\n")
        print(f'  export PATH="$PATH":{shlex.quote(str(installed))}\n')
    print("Check first which account, project or cluster this terminal uses: it may differ from what the agent saw.")
    print("Then tell the agent what happened, so that it can verify and record the result.")
    return 0


def _deny_request(arguments: argparse.Namespace) -> int:
    approvals, approval = _review(arguments.approval_id)
    approvals.decide(approval.approval_id, "denied", getpass.getuser())
    print("\nDenied.")
    return 0


def _review(approval_id: str) -> tuple[Approvals, Approval]:
    """Show everything that is being decided, and make sure that a person is looking at it."""
    if reason := _nobody_there():
        raise ApprovalError(f"Only a person can decide, in their own terminal ({reason}).")
    approvals = Approvals(load_config().db_path)
    approval = approvals.get(approval_id)
    if approval.status != "pending":
        raise ApprovalError(f"{approval_id} is already {approval.status}.")
    print(f"Request {approval.approval_id}, risk {approval.risk}")
    author = ", according to the agent" if approval.run_by == "human" else ""
    for label, text in (
        ("Environment", approval.environment),
        ("Action", approval.action),
        ("Command", approval.command),
        (f"Impact{author}", approval.impact),
        (f"Rollback{author}", approval.rollback),
    ):
        print(f"\n{label}:\n  {visible(text)}")
    if approval.plan_id is not None:
        plan = approvals.plan_detail(approval.plan_id, approval.operation_id)
        print(f"\nTerraform plan, checked just now:\n  {plan['summary']}")
        for label, key in (("Destroys", "destructive"), ("Changes access", "access")):
            for address in plan[key]:
                print(f"  {label}: {visible(address)}")
        print("  To read the full plan, replace apply with show in the command above.")
    return approvals, approval


def _nobody_there() -> str | None:
    """Why this does not look like a person at a terminal, or None when it does."""
    if agent := next((name for name in _AGENT_VARIABLES if os.environ.get(name)), None):
        return f"{agent} is set"
    return None if sys.stdin.isatty() else "there is no terminal"


def visible(text: str) -> str:
    """Show control characters as text, so a request cannot hide or rewrite what is on screen."""
    return "".join(c if c.isprintable() else "\n  " if c == "\n" else ascii(c)[1:-1] for c in text)


def _tools_install(arguments: argparse.Namespace) -> int:
    root = load_config().tools_dir
    failed = False
    for name in arguments.names or available():
        print(f"{name}: ", end="", flush=True)
        try:
            print(install_tool(name, root))
        except InstallError as error:
            print(f"failed. {error}")
            failed = True
    print(f"Tools are in {root / 'bin'}. Your own installations, if any, take priority.")
    return int(failed)


def _terraform_env_list(_: argparse.Namespace) -> None:
    print("\n".join(load_config().terraform_env) or "None. Plans see the variables of AWS, GCP, Azure and Terraform.")


def _terraform_env_add(arguments: argparse.Namespace) -> None:
    if reason := _nobody_there():
        raise ConfigError(f"Only a person can allow a variable, in their own terminal ({reason}).")
    config = load_config()
    if arguments.name not in config.terraform_env:
        values = {**config.model_dump(), "terraform_env": [*config.terraform_env, arguments.name]}
        try:
            save_config(Config(**values))
        except ValidationError as error:
            raise ConfigError("; ".join(item["msg"] for item in error.errors())) from error
    print(f"Terraform plans can see {arguments.name}, and so can the code of every project you plan.")


def _terraform_env_remove(arguments: argparse.Namespace) -> None:
    config = load_config()
    if arguments.name not in config.terraform_env:
        raise ConfigError(f"{visible(arguments.name)} is not in the list.")
    remaining = [name for name in config.terraform_env if name != arguments.name]
    save_config(config.model_copy(update={"terraform_env": remaining}))
    print(f"Removed: {arguments.name}")


def _source_list(_: argparse.Namespace) -> None:
    config = load_config()
    for name, source in config.sources.items():
        print(f"{name}  {source.type}  {source.url}  credential: {_credential_place(source)}")
    if not config.sources:
        print(f"No sources. To add one: {COMMAND} source add NAME --type prometheus --url ADDRESS")


def _credential_place(source: Source) -> str:
    if source.auth == "none":
        return "none"
    return f"from ${source.token_env}" if source.token_env else "stored privately"


def _source_add(arguments: argparse.Namespace) -> int:
    config = load_config()
    name: str = arguments.name
    if name in config.sources and not arguments.replace:
        raise ConfigError(f"{name} already exists. Add --replace to overwrite it.")
    auth: Any = arguments.auth or ("bearer" if arguments.type == "splunk" or arguments.token_env else "none")
    try:
        source = Source(
            type=arguments.type,
            url=arguments.url,
            auth=auth,
            token_env=arguments.token_env,
            ca_file=arguments.ca_file.expanduser().resolve() if arguments.ca_file else None,
        )
        # Validated as a whole, because the name is checked too.
        updated = Config(**{**config.model_dump(), "sources": {**config.sources, name: source}})
    except ValidationError as error:
        raise ConfigError("; ".join(item["msg"] for item in error.errors())) from error
    return _source_save(updated, name)


def _source_login(arguments: argparse.Namespace) -> int:
    config = load_config()
    _need_source(config, arguments.name)
    source = config.sources[arguments.name]
    if source.auth == "none" or source.token_env:
        raise ConfigError(f"{arguments.name} has no stored credential ({_credential_place(source)}).")
    return _source_save(config, arguments.name)


def _source_save(config: Config, name: str) -> int:
    """Save a source only after it has answered, so that a typing mistake is found now."""
    source, secret = config.sources[name], None
    if source.token_env:
        secret = read_credential(config, name)
    elif source.auth != "none":
        secret = _ask_secret("user:password" if source.auth == "basic" else "Token")
    endpoint = Endpoint(name, source, secret)
    try:
        answer = (prometheus if source.type == "prometheus" else splunk).check(endpoint)
    except ToolError as error:
        print(f"Not saved. {error}", file=sys.stderr)
        return 1
    save_config(config)
    path = config.credential_path(name)
    if secret and not source.token_env:
        write_private(path, secret)
    else:
        path.unlink(missing_ok=True)
    print(f"{name}: {answer}. Saved. Running clients can use it at once.")
    return 0


def _ask_secret(label: str) -> str:
    # Piped input is for scripts. As an option it would end up in the shell history.
    secret = getpass.getpass(f"{label} (not shown): ") if sys.stdin.isatty() else sys.stdin.readline()
    if not secret.strip():
        raise ConfigError("No credential was given. Nothing was changed.")
    return secret.strip()


def _source_remove(arguments: argparse.Namespace) -> None:
    config = load_config()
    _need_source(config, arguments.name)
    config.sources.pop(arguments.name)
    save_config(config)
    config.credential_path(arguments.name).unlink(missing_ok=True)
    print(f"Removed {arguments.name} and its credential.")


def _need_source(config: Config, name: str) -> None:
    if name not in config.sources:
        raise ConfigError(f"There is no source {name!r}. Configured: {', '.join(config.sources) or 'none'}.")


def _runbook_list(_: argparse.Namespace) -> int:
    folder = KNOWLEDGE_ROOT / CUSTOM_RUNBOOKS
    files = custom_files(folder)
    for file in files:
        text, problems = _review_file(file)
        notes = problems or ["ok"]
        if masked := masked_lines(text):
            notes.append(f"line {', '.join(map(str, masked))} may contain a secret, and the agent sees it masked")
        print(f"{file.relative_to(folder)}: {'; '.join(notes)}")
    if not files:
        print(f"No custom runbooks. To start one: {COMMAND} runbook new NAME")
    return 0


def _runbook_new(arguments: argparse.Namespace) -> None:
    name: str = arguments.name
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
        raise KnowledgeError(
            f"{visible(name)} is not a valid name. Use a-z, 0-9 and dashes, for example queue-backlog."
        )
    target = KNOWLEDGE_ROOT / CUSTOM_RUNBOOKS / f"{name}.md"
    skeleton = (KNOWLEDGE_ROOT / RUNBOOK_SKELETON).read_text(encoding="utf-8")
    try:
        with target.open("x", encoding="utf-8") as handle:
            handle.write(re.sub(r"(?m)^name: .*$", f"name: {name}", skeleton, count=1))
    except FileExistsError as error:
        raise KnowledgeError(f"{target} already exists.") from error
    print(f"Created {target}\nThe agent uses it once every <TODO ...> is replaced. To check: {COMMAND} runbook list")


def _runbook_add(arguments: argparse.Namespace) -> int:
    source: Path = arguments.file.expanduser()
    if reason := _nobody_there():
        raise KnowledgeError(f"Only a person can add a runbook, in their own terminal ({reason}).")
    if source.suffix != ".md" or source.name == "README.md":
        raise KnowledgeError("A runbook is a file such as queue-backlog.md.")
    text, problems = _review_file(source)
    if problems:
        raise KnowledgeError(f"{source.name} is not ready: {'; '.join(problems)}.")
    target = KNOWLEDGE_ROOT / CUSTOM_RUNBOOKS / source.name
    if target.exists() and not arguments.replace:
        raise KnowledgeError(f"{target.name} already exists. Add --replace to overwrite it.")
    print(visible(text))
    if masked := masked_lines(text):
        print("\nThese lines may contain a secret. If so, answer no and write where it is kept instead:")
        lines = text.splitlines()
        print("\n".join(f"  {number}: {visible(lines[number - 1])}" for number in masked))
    print("\nThe agent will prefer this runbook to the general ones, and people will run its commands.")
    if input("Add it? [y/N]: ").strip().lower() not in ("y", "yes"):
        print("Not added.")
        return 1
    # The text that was shown, not the file again: it could have changed meanwhile.
    write_private(target, text)
    print(f"Added {target}")
    return 0


def _review_file(file: Path) -> tuple[str, list[str]]:
    try:
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return "", [f"it cannot be read ({error})"]
    return text, review_runbook(text, file.stem)


def _memory_list(arguments: argparse.Namespace) -> None:
    for operation in Ledger(load_config().db_path).recent(limit=arguments.limit):
        request = " ".join(operation.request.split())
        print(
            f"{operation.operation_id}  {operation.started_at[:16]}  {operation.status:<11}  "
            f"{','.join(operation.domains)}  {visible(request[:70])}"
        )


def _memory_show(arguments: argparse.Namespace) -> None:
    print(Ledger(load_config().db_path).get(arguments.operation_id).model_dump_json(indent=2))


def _memory_delete(arguments: argparse.Namespace) -> int:
    ledger = Ledger(load_config().db_path)
    operation = ledger.get(arguments.operation_id)
    if not arguments.yes:
        print(f"{operation.operation_id}: {operation.request[:200]}")
        if input("Delete this operation permanently? [y/N]: ").strip().lower() not in ("y", "yes"):
            print("Kept.")
            return 1
    ledger.delete(arguments.operation_id)
    print("Deleted.")
    return 0


def _days(text: str) -> int:
    if not text.isdigit() or not 1 <= int(text) <= 36_500:
        raise argparse.ArgumentTypeError("a number of days, from 1")
    return int(text)


def _memory_stats(arguments: argparse.Namespace) -> None:
    activity = summarize_activity(load_config().db_path, arguments.days)
    print(activity.model_dump_json(indent=2) if arguments.json else _render_activity(activity))


def _render_activity(activity: Activity) -> str:
    def counts(values: dict[str, int], limit: int = 10) -> str:
        return ", ".join(f"{visible(name)} {count}" for name, count in list(values.items())[:limit]) or "none"

    lines = [
        f"Last {activity.days} days",
        f"  Operations: {counts(activity.operations)}",
        f"  Clients: {counts(activity.clients)}",
        f"  Domains: {counts(activity.domains)}",
        f"  Answers from people: {activity.human_answers}",
        f"  Approval requests: {counts(activity.approvals)}",
        f"  Documents read most: {counts(activity.documents)}",
    ]
    if activity.median_minutes is not None:
        lines.insert(2, f"  Median time to finish: {activity.median_minutes} minutes, including waiting for people")
    if activity.tools:
        lines += ["", f"  {'Tool':<26}{'calls':>7}{'failed':>8}{'retried':>9}{'median':>10}{'slowest':>10}"]
        lines += [
            f"  {use.tool:<26}{use.calls:>7}{use.failed:>8}{use.retried:>9}"
            f"{use.median_ms / 1000:>9.1f}s{use.slowest_ms / 1000:>9.1f}s"
            for use in activity.tools
        ]
    return "\n".join(lines)


def _memory_retention(arguments: argparse.Namespace) -> int:
    config = load_config()
    if arguments.days is None:
        days = config.memory_retention_days
        print(f"Operations are deleted {days} days after they were last used." if days else "Operations are kept.")
        return 0
    try:
        chosen = None if arguments.days == "forever" else _days(arguments.days)
    except argparse.ArgumentTypeError as error:
        raise ConfigError(f"Give {error}, or forever.") from error
    ledger = Ledger(config.db_path)
    old = len(ledger.unused_for(chosen)) if chosen else 0
    if old and not arguments.yes:
        print(f"This permanently deletes {old} operations now, with their plan files.")
        if input("Continue? [y/N]: ").strip().lower() not in ("y", "yes"):
            print("Nothing was changed.")
            return 1
    save_config(config.model_copy(update={"memory_retention_days": chosen}))
    if chosen is None:
        print("Operations are kept until you delete them.")
        return 0
    ledger.forget_unused(chosen)
    print(f"Deleted {old}. Operations are deleted {chosen} days after they were last used, when the server starts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
