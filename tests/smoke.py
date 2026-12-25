"""Use a fresh installation the way an AI client does: start it with the configuration it prints, and call its tools.

CI runs this after setup.sh, on the systems that the README names. Usage: smoke.py PLATFORM_AGENT PROJECT
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import anyio
from mcp import Client, StdioServerParameters

PLAYBOOK = """---
- name: Site
  hosts: localhost
  gather_facts: false
  tasks:
    - name: Ping
      ansible.builtin.ping:
"""


async def use(command: str, project: Path) -> None:
    shown = subprocess.run([command, "client", "show"], capture_output=True, text=True, check=True).stdout
    entry = json.loads(shown)["mcpServers"]["platform-agent"]
    (project / "main.tf").write_text('resource "terraform_data" "x" {\n  input = 1\n}\n')
    (project / "site.yml").write_text(PLAYBOOK)
    async with Client(StdioServerParameters(**entry)) as client:

        async def call(tool: str, **arguments: Any) -> Any:
            result = await client.call_tool(tool, arguments)
            assert not result.is_error, f"{tool}: {result.content[0].text}"
            return result.structured_content

        def passed(report: Any, *names: str) -> None:
            statuses = {check["name"]: check["status"] for check in report["checks"]}
            assert all(statuses[name] == "passed" for name in names), report

        assert len((await call("agent_list_skills"))["skills"]) == 10
        task = {"workspace": str(project), "request": "smoke test", "domains": ["terraform"]}
        target = {
            "operation_id": (await call("agent_start_operation", **task))["operation_id"],
            "directory": str(project),
        }
        passed(await call("terraform_validate", **target), "fmt", "validate")
        passed(await call("ansible_validate", **target, playbook="site.yml"), "syntax", "ansible-lint")
        assert (await call("terraform_plan", **target, environment="dev"))["summary"] == "1 to create"
    print("The installation works.")


if __name__ == "__main__":
    anyio.run(use, sys.argv[1], Path(sys.argv[2]).resolve())
