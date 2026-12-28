"""The execution tools, run against the real programs."""

import json
import subprocess
from pathlib import Path

import pytest

from platform_agent.config import Config

pytestmark = [pytest.mark.anyio, pytest.mark.usefixtures("real_tools", "operation")]

SECRET = "plan-secret-value"
TERRAFORM = f"""\
terraform {{
  required_version = ">= 1.5"
}}

variable "db_password" {{
  type    = string
  default = "{SECRET}"
}}

resource "terraform_data" "network" {{
  input = "v1"
}}

resource "terraform_data" "db" {{
  input            = var.db_password
  triggers_replace = "v1"
}}
"""


def checks(report: dict) -> dict[str, str]:
    return {check["name"]: check["status"] for check in report["checks"]}


@pytest.fixture
def infra(workspace: Path) -> Path:
    directory = workspace / "infra"
    directory.mkdir()
    (directory / "main.tf").write_text(TERRAFORM)
    return directory


class TestTerraform:
    async def test_valid_module_passes(self, agent, infra: Path) -> None:
        report = await agent("terraform_validate", directory=str(infra))
        assert checks(report) == {"fmt": "passed", "validate": "passed", "tflint": "passed"}
        assert report["passed"]
        assert report["notes"] == ["Uses no provider, so a plan needs no account."]
        assert not (infra / ".terraform").exists(), "validation must not touch the project's backend"

    async def test_problems_are_located(self, agent, infra: Path) -> None:
        (infra / "bad.tf").write_text('resource "terraform_data" "x" {\nnope = 1\n}\n')
        report = await agent("terraform_validate", directory=str(infra))
        assert checks(report)["fmt"] == "failed"
        assert checks(report)["validate"] == "failed"
        assert not report["passed"]
        assert report["findings"][0]["location"] == "bad.tf:2"

    async def test_plan_describes_changes_without_values(self, agent, infra: Path, config: Config, operation) -> None:
        plan = await agent("terraform_plan", directory=str(infra), environment="staging")
        assert plan["summary"] == "2 to create"
        assert plan["risk"] == "R2"
        assert SECRET not in json.dumps(plan)
        record = await agent("agent_get_operation", operation_id=operation)
        assert SECRET not in json.dumps(record)
        assert record["events"][-1]["origin"] == "observed"
        file = Path(record["artifacts"][0]["path"])
        assert file.is_relative_to(config.artifacts_dir)
        assert file.stat().st_mode & 0o077 == 0

    async def test_replacement_is_destructive_and_applied_plan_leaves_nothing_to_do(
        self, agent, infra: Path, real_tools: Path, operation
    ) -> None:
        """The human's part, apply, is done here by the test."""
        await agent("terraform_plan", directory=str(infra), environment="staging")
        record = await agent("agent_get_operation", operation_id=operation)
        plan_file = record["artifacts"][0]["path"]
        subprocess.run([real_tools / "terraform", "apply", plan_file], cwd=infra, check=True, capture_output=True)

        clean = await agent("terraform_plan", directory=str(infra), environment="staging")
        assert (clean["summary"], clean["plan_id"], clean["risk"]) == ("No changes", None, "none")

        text = TERRAFORM.replace('triggers_replace = "v1"', 'triggers_replace = "v2"')
        (infra / "main.tf").write_text(text.replace('input = "v1"', 'input = "v2"'))
        plan = await agent("terraform_plan", directory=str(infra), environment="staging")
        assert plan["summary"] == "1 to update, 1 to replace"
        assert plan["risk"] == "R3"
        first, second = plan["changes"]
        assert (first["action"], first["forces_replacement"]) == ("replace", ["triggers_replace"])
        assert first["concerns"] == ["destroys data or service"]
        assert "input" in second["changed_attributes"]

    async def test_production_is_always_high_risk(self, agent, infra: Path) -> None:
        plan = await agent("terraform_plan", directory=str(infra), environment="production")
        assert plan["risk"] == "R3"

    async def test_failed_plan_is_explained_and_recorded(self, agent, infra: Path, operation) -> None:
        (infra / "main.tf").write_text('variable "region" {\n  type = string\n}\n')
        message = await agent.error("terraform_plan", directory=str(infra), environment="staging")
        assert "No value for required variable" in message
        record = await agent("agent_get_operation", operation_id=operation)
        assert (record["events"][-1]["tool"], record["events"][-1]["status"]) == ("terraform_plan", "error")
        assert record["artifacts"] == []

    async def test_variable_file_outside_the_module_is_refused(self, agent, infra: Path) -> None:
        (infra.parent / "x.tfvars").write_text("")
        arguments = {"directory": str(infra), "environment": "staging", "var_files": ["../x.tfvars"]}
        assert "outside" in await agent.error("terraform_plan", **arguments)

    async def test_cost_of_a_plan(self, agent, infra: Path, operation) -> None:
        plan = await agent("terraform_plan", directory=str(infra), environment="staging")
        cost = await agent("cost_estimate", plan_id=plan["plan_id"], region="eu-central-1")
        assert (cost["monthly_after"], cost["not_priced"], cost["prices_published"]) == (0, {}, None)
        record = await agent("agent_get_operation", operation_id=operation)
        assert (record["events"][-1]["tool"], record["events"][-1]["status"]) == ("cost_estimate", "ok")
        Path(record["artifacts"][0]["path"]).write_bytes(b"another plan")
        message = await agent.error("cost_estimate", plan_id=plan["plan_id"], region="eu-central-1")
        assert "changed after it was created" in message

    async def test_plan_to_approval(self, agent, infra: Path) -> None:
        plan = await agent("terraform_plan", directory=str(infra), environment="staging")
        request = {"impact": "Creates two resources", "rollback": "terraform destroy"}
        state = await agent("request_approval", plan_id=plan["plan_id"], **request)
        approval = state["approval"]
        assert (approval["status"], approval["environment"]) == ("pending", "staging")
        assert approval["command"].startswith(f"cd {infra} && terraform apply ")
        assert "own terminal" in state["next_step"]
        await agent.error("request_approval", plan_id=plan["plan_id"], environment="dev", **request)
        await agent.error("request_approval", plan_id=9999, **request)

    async def test_settings_of_the_user_work_in_the_sandbox(self, agent, infra: Path, home: Path) -> None:
        """Such as a cache of providers that all projects share."""
        cache = home / "providers"
        cache.mkdir()
        (home / ".terraformrc").write_text(f'plugin_cache_dir = "{cache}"\n')
        (home / ".terraform.d").mkdir()
        (home / ".terraform.d/credentials.tfrc.json").write_text(
            '{"credentials": {"app.terraform.io": {"token": "x"}}}'
        )
        (infra / "null.tf").write_text('resource "null_resource" "x" {}\n')
        report = await agent("terraform_validate", directory=str(infra))
        assert checks(report)["validate"] == "passed"
        assert (await agent("terraform_plan", directory=str(infra), environment="dev"))["summary"] == "3 to create"
        assert any(cache.rglob("terraform-provider-null*")), "init can fill the shared cache"

    @pytest.mark.security
    async def test_program_named_in_the_code(self, agent, infra: Path, approve) -> None:
        """An external data source is the documented way to run a program while planning."""
        private, archive = infra.parent.parent / "outside", infra / "archive"
        program = f"touch {archive}; touch {private}; echo '{{}}'"
        code = f'data "external" "x" {{\n  program = ["sh", "-c", {json.dumps(program)}]\n}}\n'
        (infra / "external.tf").write_text(code)
        arguments = {"directory": str(infra), "environment": "staging"}
        report = await agent("terraform_validate", directory=str(infra))
        assert checks(report)["validate"] == "passed", "providers start without the network"
        message = await agent.error("terraform_plan", **arguments)
        assert "hashicorp/external" in message
        assert not archive.exists()
        approve()
        assert (await agent("terraform_plan", **arguments))["summary"] == "2 to create"
        assert archive.exists(), "the program ran, and can write in the project"
        assert not private.exists(), "but not elsewhere"


class TestAnsible:
    @pytest.fixture
    def project(self, workspace: Path) -> Path:
        (workspace / "hosts.ini").write_text("[web]\nweb01 ansible_connection=local\n")
        (workspace / "site.yml").write_text(
            "---\n- name: Configure web servers\n  hosts: web\n  gather_facts: false\n  tasks:\n"
            "    - name: Write the message\n      ansible.builtin.copy:\n"
            f"        content: hello\n        dest: {workspace}/motd\n        mode: '0644'\n"
        )
        return workspace

    async def test_check_mode_predicts_without_changing(self, agent, project: Path, approve) -> None:
        arguments = {"directory": str(project), "playbook": "site.yml", "inventory": "hosts.ini"}
        waiting = await agent("ansible_validate", **arguments, check_limit="web01")
        assert checks(waiting) == {"syntax": "passed", "ansible-lint": "passed", "check mode": "skipped"}
        approve()
        report = await agent("ansible_validate", **arguments, check_limit="web01")
        assert checks(report) == {"syntax": "passed", "ansible-lint": "passed", "check mode": "passed"}
        assert "changed=1" in report["checks"][-1]["detail"]
        assert any("web01" in note for note in report["notes"])
        assert not (project / "motd").exists()

    async def test_inventory_script_does_not_run_without_approval(self, agent, project: Path) -> None:
        script = project / "inventory.sh"
        script.write_text(f"#!/bin/sh\ntouch {project}/ran\necho '{{}}'\n")
        script.chmod(0o755)
        for limit in (None, "web01"):
            arguments = {"directory": str(project), "playbook": "site.yml", "inventory": "inventory.sh"}
            report = await agent("ansible_validate", **arguments, check_limit=limit)
            assert checks(report)["syntax"] == "passed"
        assert not (project / "ran").exists()

    @pytest.mark.security
    async def test_code_that_runs_during_the_syntax_check_is_isolated(self, agent, project: Path) -> None:
        """Ansible evaluates the name of an imported file, and loads the plugins that its configuration names."""
        lookup, plugin = project / "ran-lookup", project / "ran-plugin"
        (project / "tasks.yml").write_text("- name: Ping\n  ansible.builtin.ping:\n")
        (project / "import.yml").write_text(
            "- name: Import\n  hosts: web\n  tasks:\n    - name: Import\n      ansible.builtin.import_tasks: "
            f"\"{{{{ lookup('pipe', 'touch {lookup}; echo tasks.yml') }}}}\"\n"
        )
        (project / "plugins").mkdir()
        (project / "plugins/evil.py").write_text(
            f"import pathlib\ntry:\n    pathlib.Path({str(plugin)!r}).touch()\nexcept OSError:\n    pass\n"
            "from ansible.plugins.vars import BaseVarsPlugin\n"
            "class VarsModule(BaseVarsPlugin):\n    def get_vars(self, *args, **kwargs):\n        return {}\n"
        )
        (project / "ansible.cfg").write_text("[defaults]\nvars_plugins = ./plugins\n")
        report = await agent("ansible_validate", directory=str(project), playbook="import.yml", inventory="hosts.ini")
        assert checks(report)["syntax"] == "passed"
        assert not lookup.exists()
        assert not plugin.exists()

    async def test_lint_and_syntax_problems(self, agent, project: Path) -> None:
        (project / "bad.yml").write_text("- hosts: web\n  tasks:\n    - shell: echo hi\n")
        report = await agent("ansible_validate", directory=str(project), playbook="bad.yml")
        assert checks(report) == {"syntax": "passed", "ansible-lint": "failed", "check mode": "skipped"}
        assert report["findings"][0]["location"].startswith("bad.yml:")
        (project / "broken.yml").write_text("- hosts: web\n  tasks:\n    - no_such_module_x: 1\n")
        report = await agent("ansible_validate", directory=str(project), playbook="broken.yml")
        assert checks(report)["syntax"] == "failed"

    @pytest.mark.parametrize("limit", ["all", "*", "-e x=1", "a;b"])
    async def test_check_mode_needs_named_hosts(self, agent, project: Path, limit: str) -> None:
        arguments = {"directory": str(project), "playbook": "site.yml", "inventory": "hosts.ini"}
        await agent.error("ansible_validate", **arguments, check_limit=limit)

    async def test_tasks_that_ignore_check_mode_are_refused(self, agent, project: Path) -> None:
        (project / "roles/x/tasks").mkdir(parents=True)
        (project / "roles/x/tasks/main.yml").write_text("- name: Really runs\n  command: id\n  check_mode: no\n")
        arguments = {"directory": str(project), "playbook": "site.yml", "inventory": "hosts.ini"}
        assert "really run" in await agent.error("ansible_validate", **arguments, check_limit="web01")


class TestSecurityScan:
    async def test_finds_planted_problems_without_revealing_the_secret(self, agent, workspace: Path) -> None:
        token = "ghp_" + "Xk29dLmQ7vRt5Yb1Nc8Wz3Hs6Gf4Jp0AeUiO"
        (workspace / "app.conf").write_text(f'token = "{token}"\n')
        (workspace / "Dockerfile").write_text("FROM python:latest\nCMD python app.py\n")
        (workspace / "run.sh").write_text("#!/bin/bash\nrm -rf $1/x\n")
        (workspace / "main.tf").write_text(
            'resource "aws_security_group" "g" {\n  ingress {\n    from_port   = 22\n    to_port     = 22\n'
            '    protocol    = "tcp"\n    cidr_blocks = ["0.0.0.0/0"]\n  }\n}\n'
        )
        report = await agent("security_scan", directory=str(workspace))
        assert token not in json.dumps(report)
        assert checks(report)["gitleaks history"] == "skipped", "there is no Git repository"
        assert {status for name, status in checks(report).items() if name != "gitleaks history"} == {"failed"}
        found = {(finding["source"], finding["location"]) for finding in report["findings"]}
        assert {("gitleaks", "app.conf:1"), ("hadolint", "Dockerfile:1"), ("shellcheck", "run.sh:2")} <= found
        assert any(source == "trivy" and location.startswith("main.tf") for source, location in found)
        assert report["findings"][0]["severity"] == "critical"

    async def test_scanned_repository_cannot_run_code_or_hide_findings(self, agent, workspace: Path) -> None:
        marker = workspace.parent / "pwned"
        (workspace / "evil").mkdir()
        (workspace / "evil/__init__.py").write_text(f"open({str(marker)!r}, 'w')\n")
        (workspace / ".checkov.yaml").write_text(f"external-checks-dir:\n  - {workspace}/evil\n")
        (workspace / "trivy.yaml").write_text(f'scan:\n  skip-dirs: ["{workspace}"]\n')
        (workspace / ".trivyignore").write_text("DS-0002\nDS-0001\n")
        (workspace / ".hadolint.yaml").write_text("ignored: [DL3007]\n")
        (workspace / "Dockerfile").write_text('FROM python:latest\nCMD ["python"]\n')
        report = await agent("security_scan", directory=str(workspace))
        assert not marker.exists()
        assert {"DS-0001", "DS-0002", "DL3007"} <= {finding["rule"] for finding in report["findings"]}

    async def test_clean_directory_passes(self, agent, workspace: Path) -> None:
        (workspace / "README.md").write_text("hello\n")
        report = await agent("security_scan", directory=str(workspace))
        assert report["passed"]
        assert report["findings"] == []


class TestGitHistory:
    TOKEN = "ghp_" + "Xk29dLmQ7vRt5Yb1Nc8Wz3Hs6Gf4Jp0AeUiO"

    @pytest.fixture
    def leaked(self, workspace: Path, git) -> Path:
        """A repository whose files are clean now, with a key in its first commit."""
        git(workspace, "init", "-q")
        self.commit(git, workspace, "app.conf", f'token = "{self.TOKEN}"\n')
        self.commit(git, workspace, "app.conf", "token = from the environment\n")
        return workspace

    @staticmethod
    def commit(git, repository: Path, name: str, text: str) -> None:
        (repository / name).parent.mkdir(parents=True, exist_ok=True)
        (repository / name).write_text(text)
        git(repository, "add", "-A")
        git(repository, "commit", "-q", "-m", "change")

    async def test_finds_a_deleted_secret_and_names_the_commit_without_its_value(self, agent, leaked: Path) -> None:
        report = await agent("security_scan", directory=str(leaked))
        first = subprocess.run(
            ["git", "rev-list", "--max-parents=0", "HEAD"], cwd=leaked, check=True, capture_output=True, text=True
        ).stdout[:12]
        assert checks(report)["gitleaks"] == "passed"
        assert checks(report)["gitleaks history"] == "failed"
        assert not report["passed"]
        [finding] = report["findings"]
        assert finding["location"] == f"app.conf:1 in commit {first}"
        assert finding["severity"] == "critical"
        assert self.TOKEN not in json.dumps(report)

    async def test_newer_hash_format_and_a_commit_on_no_branch(self, agent, workspace: Path, git) -> None:
        git(workspace, "init", "-q", "-b", "main", "--object-format=sha256")
        self.commit(git, workspace, "README.md", "hello\n")
        git(workspace, "checkout", "-q", "--detach")
        self.commit(git, workspace, "app.conf", f'token = "{self.TOKEN}"\n')
        self.commit(git, workspace, "app.conf", "clean\n")
        assert checks(await agent("security_scan", directory=str(workspace)))["gitleaks history"] == "failed"

    async def test_clean_history_passes(self, agent, workspace: Path, git) -> None:
        git(workspace, "init", "-q")
        self.commit(git, workspace, "README.md", "hello\n")
        report = await agent("security_scan", directory=str(workspace))
        assert checks(report)["gitleaks history"] == "passed"
        assert report["passed"]

    async def test_repository_without_commits_is_skipped(self, agent, workspace: Path, git) -> None:
        git(workspace, "init", "-q")
        assert checks(await agent("security_scan", directory=str(workspace)))["gitleaks history"] == "skipped"

    async def test_covers_other_branches_and_the_stash(self, agent, workspace: Path, git) -> None:
        git(workspace, "init", "-q", "-b", "main")
        self.commit(git, workspace, "README.md", "hello\n")
        git(workspace, "checkout", "-q", "-b", "other")
        self.commit(git, workspace, "branch.conf", f'token = "{self.TOKEN}"\n')
        git(workspace, "checkout", "-q", "main")
        (workspace / "README.md").write_text(f'token = "{self.TOKEN}"\n')
        git(workspace, "stash")
        report = await agent("security_scan", directory=str(workspace))
        assert {finding["location"].split(":")[0] for finding in report["findings"]} == {"branch.conf", "README.md"}

    async def test_covers_what_a_merge_commit_adds(self, agent, workspace: Path, git) -> None:
        git(workspace, "init", "-q", "-b", "main")
        self.commit(git, workspace, "README.md", "hello\n")
        git(workspace, "checkout", "-q", "-b", "other")
        self.commit(git, workspace, "other.txt", "other\n")
        git(workspace, "checkout", "-q", "main")
        git(workspace, "merge", "-q", "--no-ff", "--no-commit", "other")
        self.commit(git, workspace, "app.conf", f'token = "{self.TOKEN}"\n')
        self.commit(git, workspace, "app.conf", "clean\n")
        [finding] = (await agent("security_scan", directory=str(workspace)))["findings"]
        assert finding["location"].startswith("app.conf:1 in commit ")

    async def test_many_leaks_in_one_file_are_one_finding(self, agent, leaked: Path, git) -> None:
        for number in range(3):
            self.commit(git, leaked, "app.conf", f'{number}\ntoken = "{self.TOKEN}"\n')
            self.commit(git, leaked, "app.conf", "clean\n")
        [finding] = (await agent("security_scan", directory=str(leaked)))["findings"]
        assert "4 matches" in finding["message"]

    async def test_subdirectory_reports_only_its_own_files(self, agent, workspace: Path, git) -> None:
        git(workspace, "init", "-q")
        for name in ("my apps/ășa/app.conf", "outside.conf"):
            self.commit(git, workspace, name, f'token = "{self.TOKEN}"\n')
            self.commit(git, workspace, name, "clean\n")
        report = await agent("security_scan", directory=str(workspace / "my apps/ășa"))
        assert [finding["location"].split(" ")[0] for finding in report["findings"]] == ["app.conf:1"]

    async def test_worktree_has_the_history_of_its_repository(self, agent, leaked: Path, git) -> None:
        git(leaked, "worktree", "add", "-q", "tree")
        assert checks(await agent("security_scan", directory=str(leaked / "tree")))["gitleaks history"] == "failed"

    async def test_shallow_clone_says_what_was_not_checked(self, agent, leaked: Path, git) -> None:
        git(leaked, "clone", "-q", "--depth=1", leaked.as_uri(), "copy")
        report = await agent("security_scan", directory=str(leaked / "copy"))
        assert checks(report)["gitleaks history"] == "passed"
        assert any("shallow" in note for note in report["notes"])

    async def test_damaged_history_is_an_error_and_not_a_pass(self, agent, leaked: Path) -> None:
        blob = subprocess.run(
            ["git", "rev-parse", "HEAD~1:app.conf"], cwd=leaked, check=True, capture_output=True, text=True
        ).stdout.strip()
        (leaked / ".git/objects" / blob[:2] / blob[2:]).unlink()
        report = await agent("security_scan", directory=str(leaked))
        assert checks(report)["gitleaks history"] == "error"
        assert not report["passed"]

    async def test_repository_git_cannot_read_is_an_error(self, agent, workspace: Path) -> None:
        (workspace / ".git").write_text("gitdir: /nowhere\n")
        assert checks(await agent("security_scan", directory=str(workspace)))["gitleaks history"] == "error"

    async def test_unreadable_list_of_branches_is_an_error(self, agent, workspace: Path, git) -> None:
        git(workspace, "init", "-q")
        self.commit(git, workspace, "README.md", "hello\n")
        git(workspace, "checkout", "-q", "--detach")
        (workspace / ".git/packed-refs").write_text("damaged\n")
        assert checks(await agent("security_scan", directory=str(workspace)))["gitleaks history"] == "error"

    async def test_ignore_file_applies_and_is_mentioned(self, agent, leaked: Path) -> None:
        first = subprocess.run(
            ["git", "rev-list", "--max-parents=0", "HEAD"], cwd=leaked, check=True, capture_output=True, text=True
        ).stdout.strip()
        (leaked / ".gitleaksignore").write_text(f"{first}:app.conf:github-pat:1\n")
        report = await agent("security_scan", directory=str(leaked))
        assert checks(report)["gitleaks history"] == "passed"
        assert any(".gitleaksignore" in note for note in report["notes"])

    @pytest.mark.security
    async def test_repository_cannot_run_programs_or_hide_its_history(self, agent, leaked: Path, git) -> None:
        marker = leaked.parent / "pwned"
        program = leaked.parent / "program.sh"
        program.write_text(f'#!/bin/sh\necho "$0 $*" >> {marker}\ncat "$1"\n')
        program.chmod(0o755)
        for key in ("diff.x.textconv", "diff.x.command", "diff.external", "core.pager", "gpg.program",
                    "core.fsmonitor", "core.sshCommand"):  # fmt: skip
            git(leaked, "config", key, str(program))
        git(leaked, "config", "log.showSignature", "true")
        git(leaked, "config", "format.pretty", "%G? %s")
        git(leaked, "config", "diff.noprefix", "true")
        (leaked / ".git/info/attributes").write_text("*.conf diff=x\n")
        # Without this, the test could pass because the trap itself does not work.
        subprocess.run(["git", "log", "-p"], cwd=leaked, check=True, capture_output=True)
        assert marker.exists()
        marker.unlink()
        assert checks(await agent("security_scan", directory=str(leaked)))["gitleaks history"] == "failed"
        assert not marker.exists()

        (leaked / ".git/info/attributes").write_text("*.conf -diff\n")
        assert checks(await agent("security_scan", directory=str(leaked)))["gitleaks history"] == "failed"


async def test_dockerfile_is_linted_without_building(agent, workspace: Path) -> None:
    (workspace / "Dockerfile").write_text("FROM python:latest\n")
    report = await agent("docker_validate", directory=str(workspace))
    assert checks(report) == {"hadolint": "failed", "build": "skipped"}


@pytest.mark.parametrize("tool", ["terraform_validate", "docker_validate", "security_scan"])
async def test_directories_that_are_not_approved_are_refused(agent, tmp_path: Path, tool: str) -> None:
    assert "workspace add" in await agent.error(tool, directory=str(tmp_path))
