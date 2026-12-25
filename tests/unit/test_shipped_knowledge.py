"""The skills, runbooks, references and templates in this repository keep the same shape."""

import re

import pytest

from platform_agent.knowledge import (
    KNOWLEDGE_ROOT,
    RUNBOOK_SECTIONS,
    RUNBOOK_SKELETON,
    Document,
    Knowledge,
    review_runbook,
)
from platform_agent.tools.aws import _allow

KNOWLEDGE = Knowledge(KNOWLEDGE_ROOT)
# Custom runbooks belong to whoever runs these tests.
DOCUMENTS = [document for document in KNOWLEDGE.documents() if not document.custom]


def test_every_required_skill_exists() -> None:
    assert {skill.name for skill in KNOWLEDGE.skills()} == {
        "terraform", "ansible", "kubernetes", "docker", "cloud",
        "security", "cicd-gitops", "sre", "observability", "automation",
    }  # fmt: skip


def test_every_initial_runbook_exists() -> None:
    assert {document.name for document in DOCUMENTS if document.kind == "runbook"} >= {
        "terraform-state-recovery", "terraform-import-existing-resource", "terraform-provider-upgrade",
        "kubernetes-pod-crashloop", "kubernetes-pending-pod", "kubernetes-node-not-ready",
        "docker-image-build-failure", "aws-iam-access-denied", "gke-node-pool-capacity",
        "prometheus-target-down", "splunk-search-troubleshooting", "incident-first-response",
        "incident-investigation",
    }  # fmt: skip


def test_template_is_returned_with_its_files() -> None:
    template = KNOWLEDGE.document("templates/dockerfile-python/TEMPLATE.md")
    assert template.kind == "template"
    assert "## File `Dockerfile`" in template.content
    assert "## File `.dockerignore`" in template.content
    assert "USER 10001:10001" in template.content


def test_operations_named_in_runbooks_are_allowed() -> None:
    """A runbook must not send the agent to an AWS operation that the tool refuses."""
    named = set()
    for document in DOCUMENTS:
        for line in document.content.splitlines():
            if "aws_inspect" in line:
                named |= set(re.findall(r"`([a-z0-9]+) ((?:describe|list|get|lookup|filter)-[a-z-]+)`", line))
    assert ("elbv2", "describe-target-health") in named
    for service, operation in named:
        _allow(service, operation)


@pytest.mark.parametrize("document", DOCUMENTS, ids=lambda document: document.path)
def test_document_shape(document: Document) -> None:
    stem = document.path.removesuffix("/SKILL.md").removesuffix("/TEMPLATE.md").removesuffix(".md").rsplit("/", 1)[-1]
    assert document.name == stem
    assert 20 <= len(document.description) <= 300
    assert len(document.content.split("\n## File ")[0].split()) < 1500, "move long material into a separate reference"
    known = {other.path for other in DOCUMENTS}
    for link in re.findall(r"`((?:skills|runbooks|references|templates)/[^`]+\.md)`", document.content):
        assert link in known, f"dead link to {link}"


@pytest.mark.parametrize("document", [d for d in DOCUMENTS if d.kind == "runbook"], ids=lambda document: document.name)
def test_runbook_has_every_section_in_order(document: Document) -> None:
    assert re.findall(r"^## (.+)$", document.content, re.MULTILINE) == list(RUNBOOK_SECTIONS)


def test_skeleton_of_a_custom_runbook_is_complete_once_filled_in() -> None:
    skeleton = (KNOWLEDGE_ROOT / RUNBOOK_SKELETON).read_text()
    filled = re.sub(r"<TODO [^>]*>", "a value that someone wrote", skeleton)
    assert review_runbook(filled, "queue") == ["the name in the frontmatter must be queue, like the file"]


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("pod CrashLoopBackOff restarting", "runbooks/kubernetes-pod-crashloop.md"),
        ("terraform state lost corrupted", "runbooks/terraform-state-recovery.md"),
        ("AccessDenied not authorized iam", "runbooks/aws-iam-access-denied.md"),
        ("pod pending unschedulable", "runbooks/kubernetes-pending-pod.md"),
        ("splunk search no results", "runbooks/splunk-search-troubleshooting.md"),
        ("service returns errors latency spike find cause", "runbooks/incident-investigation.md"),
        ("import existing resource terraform", "runbooks/terraform-import-existing-resource.md"),
        ("terraform drift manual change console", "runbooks/terraform-drift.md"),
        ("deployment rollout stuck ProgressDeadlineExceeded", "runbooks/kubernetes-rollout-stuck.md"),
        ("ingress 502 bad gateway service", "runbooks/kubernetes-service-unreachable.md"),
        ("certificate has expired cert-manager", "runbooks/tls-certificate-expiry.md"),
        ("postgres too many clients connections", "runbooks/database-connection-exhaustion.md"),
        ("aws bill cost increase", "runbooks/aws-cost-spike.md"),
        ("github actions pipeline failing", "runbooks/ci-pipeline-failure.md"),
        ("leaked api key committed git", "runbooks/secret-leak-response.md"),
        ("ansible unreachable ssh permission denied publickey", "runbooks/ansible-host-unreachable.md"),
        ("no space left on device disk full", "runbooks/linux-disk-full.md"),
    ],
)
def test_realistic_question_finds_its_runbook_first(question: str, expected: str) -> None:
    runbooks = [m.path for m in KNOWLEDGE.search(question).matches if m.kind == "runbook" and not m.custom]
    assert runbooks[0] == expected


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("terraform aws vpc subnets", "templates/terraform-aws-network/TEMPLATE.md"),
        ("terraform remote state backend s3 module", "templates/terraform-aws-root/TEMPLATE.md"),
        ("kubernetes deployment manifests web service", "templates/kubernetes-web-service/TEMPLATE.md"),
        ("python dockerfile", "templates/dockerfile-python/TEMPLATE.md"),
        ("github actions terraform oidc", "templates/github-actions-terraform/TEMPLATE.md"),
        ("ansible playbook systemd service", "templates/ansible-service/TEMPLATE.md"),
        ("opentelemetry collector config", "templates/opentelemetry-collector/TEMPLATE.md"),
        ("write runbook after incident", "templates/custom-runbook/TEMPLATE.md"),
    ],
)
def test_realistic_question_finds_its_template_first(question: str, expected: str) -> None:
    templates = [m.path for m in KNOWLEDGE.search(question).matches if m.kind == "template"]
    assert templates[0] == expected
