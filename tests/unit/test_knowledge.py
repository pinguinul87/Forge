"""Knowledge is resolved in a fixed order, and gaps are reported instead of hidden."""

from pathlib import Path

import pytest

from platform_agent.knowledge import Knowledge, KnowledgeError


def write(root: Path, path: str, name: str, description: str, body: str) -> None:
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    write(
        tmp_path,
        "skills/terraform/SKILL.md",
        "terraform",
        "Infrastructure as code",
        "Use remote state locking.",
    )
    write(tmp_path, "skills/terraform/references/modules.md", "modules", "Module design", "Pin module versions.")
    write(tmp_path, "skills/docker/SKILL.md", "docker", "Container images", "Run as non-root.")
    write(
        tmp_path,
        "runbooks/terraform-state-recovery.md",
        "terraform-state-recovery",
        "Recover lost Terraform state",
        "Restore the state from a bucket version. State locking must be on. State state state.",
    )
    write(
        tmp_path,
        "references/state-standard.md",
        "state-standard",
        "State storage",
        "State locking is required.",
    )
    return tmp_path


def test_search_answers_in_resolution_order(root: Path) -> None:
    result = Knowledge(root).search("state locking")
    assert [match.kind for match in result.matches] == ["skill", "runbook", "reference"]
    assert result.uncovered_terms == []


def test_search_reports_terms_no_document_covers(root: Path) -> None:
    result = Knowledge(root).search("terraform pgbouncer failover")
    assert result.uncovered_terms == ["pgbouncer", "failover"]


def test_weak_matches_are_dropped_so_no_answer_is_visible(root: Path) -> None:
    result = Knowledge(root).search("quantum flux state capacitor")
    assert result.matches == []


@pytest.mark.parametrize("query", ['state" OR 1', "state*", "NEAR(state)", "col:state", "-state", "state'); --"])
def test_query_syntax_is_treated_as_plain_text(root: Path, query: str) -> None:
    Knowledge(root).search(query)


@pytest.mark.parametrize("query", ["", "   ", "!!!", "the of and"])
def test_query_without_searchable_words_is_rejected(root: Path, query: str) -> None:
    with pytest.raises(KnowledgeError):
        Knowledge(root).search(query)


def test_skill_lists_its_materials(root: Path) -> None:
    skill = Knowledge(root).skill("terraform")
    assert "remote state locking" in skill.content
    assert skill.materials == ["skills/terraform/references/modules.md"]


def test_unknown_skill_names_the_available_ones(root: Path) -> None:
    with pytest.raises(KnowledgeError, match="docker, terraform"):
        Knowledge(root).skill("teraform")


@pytest.mark.parametrize("path", ["../secret.md", "/etc/passwd", "skills/terraform", "runbooks/../../secret.md"])
def test_only_knowledge_documents_can_be_read(root: Path, path: str) -> None:
    (root.parent / "secret.md").write_text("---\nname: s\ndescription: s\n---\n")
    with pytest.raises(KnowledgeError):
        Knowledge(root).document(path)


def test_edits_are_visible_without_a_restart(root: Path) -> None:
    knowledge = Knowledge(root)
    knowledge.search("state")
    write(root, "runbooks/new.md", "new", "Etcd defragmentation", "Defragment etcd.")
    assert knowledge.search("etcd").matches[0].path == "runbooks/new.md"


def test_document_without_frontmatter_is_a_named_error(root: Path) -> None:
    (root / "runbooks/broken.md").write_text("# no frontmatter")
    with pytest.raises(KnowledgeError, match=r"runbooks/broken\.md"):
        Knowledge(root).documents()


def test_files_that_macos_adds_to_a_copy_are_ignored(root: Path) -> None:
    write(root, "templates/service/TEMPLATE.md", "service", "A service", "Copy it.")
    (root / "templates/service/.dockerignore").write_text(".git\n")
    for folder in ("skills/docker/._SKILL.md", "templates/service/._TEMPLATE.md", "templates/service/._.dockerignore"):
        (root / folder).write_bytes(b"\x00\x05\x16\x07\xa3")
    knowledge = Knowledge(root)
    assert [skill.name for skill in knowledge.skills()] == ["docker", "terraform"]
    template = knowledge.document("templates/service/TEMPLATE.md")
    assert ".dockerignore" in template.content and "._" not in template.content
