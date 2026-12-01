from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SCOPES = ("backend", "deploy", "bridges", "muse", ".agents")
FILES = [
    path
    for directory in SCOPES
    for path in (ROOT / directory).rglob("*")
    if path.is_file()
    and (
        path.name in {"Dockerfile", "SKILL.md", "Caddyfile"}
        or path.suffix in {".sh", ".conf"}
        or path.name.endswith((".conf.template", ".service", ".service.example"))
        or path.name.startswith("docker-compose")
    )
]


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.relative_to(ROOT).as_posix())
def test_repository_formats(path):
    content = path.read_bytes()
    assert b"\r" not in content
    assert content and content.splitlines()[0].strip() == content.splitlines()[0]
    assert content.splitlines()[0]
    if path.suffix == ".sh":
        assert content.startswith(b"#!/usr/bin/env bash\n")
    if path.name == "SKILL.md":
        assert content.startswith(b"---\n")
        _, marker, after = content.partition(b"\n---\n")
        assert marker and after.strip()
        frontmatter = yaml.safe_load(content[4:].split(b"\n---\n", 1)[0])
        assert isinstance(frontmatter, dict)
        for key in ("name", "description"):
            assert isinstance(frontmatter.get(key), str) and frontmatter[key].strip()
