"""Runbooks of the user's team come first, and a mistake in one never makes the others unavailable."""

from pathlib import Path

import pytest

from platform_agent.knowledge import Knowledge, KnowledgeError, masked_lines, review_runbook

pytestmark = pytest.mark.security

GOOD = """---
name: queue-backlog
description: Checkout queue backlog after a deploy, with ConsumerTimeout in the logs
---

Applies to: production, checkout-worker.

## Symptoms

- ConsumerTimeout, and the checkout queue grows.

## Prerequisites

## Read-only checks

## Diagnosis

## Remediation

## Risks

## Rollback

## Verification
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "runbooks/custom").mkdir(parents=True)
    (tmp_path / "runbooks/custom/README.md").write_text("# Queue notes for people")
    for name in ("queue-a", "queue-b", "queue-c", "queue-d", "queue-e"):
        (tmp_path / f"runbooks/{name}.md").write_text(
            f"---\nname: {name}\ndescription: Checkout queue backlog\n---\n\nqueue queue backlog ConsumerTimeout\n"
        )
    return tmp_path


def add(root: Path, text: str = GOOD, path: str = "queue-backlog.md") -> str:
    file = root / "runbooks/custom" / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    return f"runbooks/custom/{path}"


def test_custom_comes_first_and_general_ones_stay_visible(root: Path) -> None:
    path = add(root)
    matches = Knowledge(root).search("checkout queue backlog").matches
    assert (matches[0].path, matches[0].custom) == (path, True)
    assert [match.custom for match in matches[1:]] == [False] * 4


def test_custom_runbook_about_something_else_is_not_offered(root: Path) -> None:
    add(root, GOOD.replace("queue", "printer").replace("Checkout", "Office").replace("backlog", "jam"))
    assert not any(match.custom for match in Knowledge(root).search("checkout queue backlog").matches)


def test_cloned_team_repository_works_without_its_readme_and_hidden_files(root: Path) -> None:
    path = add(root, path="team/payments/queue-backlog.md")
    add(root, "# About this repository", "team/README.md")
    add(root, "# Template", "team/.github/pull_request_template.md")
    knowledge = Knowledge(root)
    assert [document.path for document in knowledge.documents() if document.custom] == [path]
    assert knowledge.unusable() == []


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"# no frontmatter", "frontmatter"),
        (b"---\nname: x\n---\n", "description"),
        (b"---\nname: x\ndescription: Queue: backlog\n---\n", "Quote text that contains a colon"),
        (b"---\nname: x\ndescription: \xff\n---\n", "utf-8"),
        (GOOD.replace("- ConsumerTimeout", "- <TODO message>").encode(), "unfinished"),
    ],
)
def test_unusable_runbook_is_reported_and_the_rest_still_works(root: Path, content: bytes, reason: str) -> None:
    (root / "runbooks/custom/broken.md").write_bytes(content)
    good = add(root)
    result = Knowledge(root).search("checkout queue backlog")
    assert result.matches[0].path == good
    assert len(result.unusable) == 1
    assert result.unusable[0].startswith("runbooks/custom/broken.md: ")
    with pytest.raises(KnowledgeError, match=rf"(?i)broken\.md: .*({reason})"):
        Knowledge(root).document("runbooks/custom/broken.md")


def test_secret_in_a_custom_runbook_does_not_reach_the_model(root: Path) -> None:
    path = add(root, GOOD.replace("## Risks", "Connect with password=hunter2hunter2 first.\n\n## Risks"))
    assert "hunter2" not in Knowledge(root).document(path).content
    assert "hunter2" not in Knowledge(root).search("password first connect checkout").model_dump_json()


def test_lines_that_look_like_a_secret_are_named() -> None:
    assert masked_lines(GOOD) == []
    assert masked_lines("one\ntoken=abcd1234efgh5678\n-----BEGIN PRIVATE KEY-----\nthree") == [2, 3]


def test_review_accepts_a_good_runbook() -> None:
    assert review_runbook(GOOD, "queue-backlog") == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (("name: queue-backlog", "name: other"), "like the file"),
        (("Checkout queue backlog after a deploy, with ConsumerTimeout in the logs", "Queue"), "20 to 300"),
        (("## Rollback\n", ""), "missing sections: Rollback"),
        (("Applies to: production", "Applies to: <TODO where>"), "unfinished"),
        (("---\nname", "name"), "frontmatter"),
    ],
)
def test_review_names_the_problem(change: tuple[str, str], problem: str) -> None:
    problems = review_runbook(GOOD.replace(*change), "queue-backlog")
    assert len(problems) == 1
    assert problem in problems[0]
