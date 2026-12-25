"""Skills, runbooks, references and templates: loading and search over local Markdown.

The files are few and small, so the index is rebuilt for each search. Edits are visible immediately
and there is no cache to go stale.

Runbooks in runbooks/custom are written by the user's team for their own systems. They come before the
general ones, and a mistake in one of them never makes the rest unavailable.
"""

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel

from platform_agent.security.redaction import redact

KNOWLEDGE_ROOT = Path(__file__).resolve().parents[2]

Kind = Literal["skill", "runbook", "reference", "template"]
# The order in which knowledge is resolved. Whatever these do not cover goes to a human.
_TIERS: tuple[tuple[Kind, str], ...] = (
    ("skill", "skills"),
    ("runbook", "runbooks"),
    ("reference", "references"),
    ("template", "templates"),
)
CUSTOM_RUNBOOKS = "runbooks/custom"
RUNBOOK_SKELETON = "templates/custom-runbook/runbook.md"
RUNBOOK_SECTIONS = (
    "Symptoms", "Prerequisites", "Read-only checks", "Diagnosis", "Remediation", "Risks", "Rollback", "Verification",
)  # fmt: skip
_UNFINISHED = "<TODO"
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n(.*)\Z", re.DOTALL)
_MIN_COVERAGE = 0.5
_STOPWORDS = frozenset(
    """
    a an and are as at be by can do does for from how i in is it my not of on or our the this to use
    what when where which why with you your
    ai ale am ca care ce cu cum de din este fi imi in la mai nu o pe pentru sa se si sunt un una unde
    """.split()  # noqa: SIM905
)


class KnowledgeError(Exception):
    """The request cannot be answered from the knowledge base. Safe to show to the model."""


class DocumentInfo(BaseModel):
    kind: Kind
    name: str
    description: str
    path: str
    custom: bool = False
    """Written by the user's team for their own systems, so it comes before general advice."""


class Document(DocumentInfo):
    content: str
    materials: list[str] = []


class Match(DocumentInfo):
    excerpt: str
    matched_terms: list[str]


class SearchResult(BaseModel):
    matches: list[Match]
    uncovered_terms: list[str]
    unusable: list[str] = []
    """Custom runbooks that were not searched, and why."""


class Knowledge:
    def __init__(self, root: Path = KNOWLEDGE_ROOT) -> None:
        self._root = root

    def documents(self) -> list[Document]:
        """Every document, in resolution order."""
        return self._scan()[0]

    def unusable(self) -> list[str]:
        """Custom runbooks that cannot be used yet, each with the reason."""
        return self._scan()[1]

    def _scan(self) -> tuple[list[Document], list[str]]:
        documents, unusable = [], []
        custom = self._root / CUSTOM_RUNBOOKS
        for kind, folder in _TIERS:
            if kind == "runbook":
                for file in custom_files(custom):
                    try:
                        documents.append(self._load(kind, file, custom=True))
                    except (KnowledgeError, OSError) as error:
                        unusable.append(str(error))
            for file in sorted((self._root / folder).rglob("TEMPLATE.md" if kind == "template" else "*.md")):
                if not file.is_relative_to(custom) and not _added_by_macos(file):
                    documents.append(self._load(kind, file))
        return documents, unusable

    def skills(self) -> list[Document]:
        return [document for document in self.documents() if document.path.endswith("/SKILL.md")]

    def skill(self, name: str) -> Document:
        documents = self.documents()
        path = f"skills/{name}/SKILL.md"
        for document in documents:
            if document.path == path:
                folder = path.removesuffix("SKILL.md")
                document.materials = [d.path for d in documents if d.path.startswith(folder) and d.path != path]
                return document
        available = ", ".join(skill.name for skill in self.skills())
        raise KnowledgeError(f"No skill named {name!r}. Available skills: {available}.")

    def document(self, path: str) -> Document:
        # Looking the path up among known documents, instead of opening it, rules out path traversal.
        documents, unusable = self._scan()
        for document in documents:
            if document.path == path:
                return document
        for reason in unusable:
            if reason.startswith(f"{path}: "):
                raise KnowledgeError(reason)
        raise KnowledgeError(f"No document at {path!r}. Use agent_search_knowledge to find valid paths.")

    def search(self, query: str, limit_per_kind: int = 4) -> SearchResult:
        terms = search_terms(query)
        if not terms:
            raise KnowledgeError("The query has no searchable words. Use specific technical keywords.")
        documents, unusable = self._scan()
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute(
                "CREATE VIRTUAL TABLE docs USING fts5(name, description, body, "
                "tokenize='porter unicode61 remove_diacritics 2')"
            )
            db.executemany(
                "INSERT INTO docs(rowid, name, description, body) VALUES (?, ?, ?, ?)",
                ((i, d.name.replace("-", " "), d.description, d.content) for i, d in enumerate(documents)),
            )
            hits: dict[int, list[str]] = {}
            covered = set()
            for term in terms:
                for (row,) in db.execute("SELECT rowid FROM docs WHERE docs MATCH ?", (f'"{term}"',)):
                    hits.setdefault(row, []).append(term)
                    covered.add(term)
            ranked = db.execute(
                "SELECT rowid, snippet(docs, 2, '', '', ' … ', 32) FROM docs WHERE docs MATCH ? "
                "ORDER BY bm25(docs, 10, 5, 1)",
                (" OR ".join(f'"{term}"' for term in terms),),
            ).fetchall()

        # Partial matches are normal, but a document sharing one word with the question is not an answer.
        strong = [(row, excerpt) for row, excerpt in ranked if len(hits[row]) >= _MIN_COVERAGE * len(terms)]
        strong.sort(key=lambda item: -len(hits[item[0]]))
        matches = [
            Match(
                **documents[row].model_dump(include=set(DocumentInfo.model_fields)),
                excerpt=" ".join(excerpt.split()),
                matched_terms=hits[row],
            )
            for kind, _ in _TIERS
            for custom in (True, False)
            for row, excerpt in [
                hit for hit in strong if (documents[hit[0]].kind, documents[hit[0]].custom) == (kind, custom)
            ][:limit_per_kind]
        ]
        uncovered = [term for term in terms if term not in covered]
        return SearchResult(matches=matches, uncovered_terms=uncovered, unusable=unusable)

    def _load(self, kind: Kind, file: Path, custom: bool = False) -> Document:
        path = file.relative_to(self._root).as_posix()
        try:
            text = file.read_text(encoding="utf-8")
            if custom and _UNFINISHED in text:
                raise ValueError(f"unfinished, it still contains {_UNFINISHED} ...>")
            meta, body = _parse(text)
            if custom:
                # Nobody reviewed these for this repository, and whatever is returned goes to the model.
                meta, body = {key: redact(str(value)) for key, value in meta.items()}, redact(body)
            return Document(
                kind=kind,
                name=meta["name"],
                description=meta["description"],
                path=path,
                custom=custom,
                content=body.strip() + (_attached(file.parent) if kind == "template" else ""),
            )
        except KeyError as error:
            raise KnowledgeError(f"{path}: the frontmatter needs {error}.") from error
        except ValueError as error:
            raise KnowledgeError(f"{path}: {error}") from error


def _added_by_macos(file: Path) -> bool:
    """Copying a folder from a Mac can add these. They are not text."""
    return file.name == ".DS_Store" or file.name.startswith("._")


def custom_files(folder: Path) -> list[Path]:
    """The runbooks in a folder and its subfolders. A cloned repository also has a README and hidden folders."""
    return [
        file
        for file in sorted(folder.rglob("*.md"))
        if file.name != "README.md" and not any(part.startswith(".") for part in file.relative_to(folder).parts)
    ]


def review_runbook(text: str, stem: str) -> list[str]:
    """What to improve in a runbook. An empty list means it has the shape of the shipped ones."""
    try:
        meta, body = _parse(text)
    except ValueError as error:
        return [str(error)]
    problems = []
    if meta.get("name") != stem:
        problems.append(f"the name in the frontmatter must be {stem}, like the file")
    if not 20 <= len(str(meta.get("description") or "")) <= 300:
        problems.append("the description needs 20 to 300 characters: it decides when the runbook is found")
    if _UNFINISHED in text:
        problems.append(f"unfinished, it still contains {_UNFINISHED} ...>")
    sections = re.findall(r"^## (.+?)\s*$", body, re.MULTILINE)
    if missing := [section for section in RUNBOOK_SECTIONS if section not in sections]:
        problems.append(f"missing sections: {', '.join(missing)}")
    return problems


def masked_lines(text: str) -> list[int]:
    """Lines that look like they contain a secret. The agent sees them masked, which can also hit harmless text."""
    return [number for number, line in enumerate(text.splitlines(), start=1) if redact(line) != line]


def _parse(text: str) -> tuple[dict[str, Any], str]:
    parts = _FRONTMATTER.match(text)
    try:
        meta = yaml.safe_load(parts[1]) if parts else None
    except yaml.YAMLError as error:
        place = getattr(error, "problem", None) or "syntax error"
        raise ValueError(f"the frontmatter is not valid YAML ({place}). Quote text that contains a colon") from error
    if not parts or not isinstance(meta, dict):
        raise ValueError("it must start with frontmatter that has a name and a description")
    return meta, parts[2]


def _attached(folder: Path) -> str:
    """The files of a template, so that one call returns all of it."""
    files = [
        file
        for file in sorted(folder.rglob("*"))
        if file.is_file() and file.name != "TEMPLATE.md" and not _added_by_macos(file)
    ]
    return "".join(
        f"\n\n## File `{file.relative_to(folder).as_posix()}`\n\n```\n{file.read_text(encoding='utf-8').rstrip()}\n```"
        for file in files
    )


def search_terms(text: str) -> list[str]:
    """Split free text into unique plain words, so no search operator reaches SQLite."""
    words = re.findall(r"\w+", text.lower())
    return list(dict.fromkeys(word for word in words if word not in _STOPWORDS))[:24]
