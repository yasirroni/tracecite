import re
from pathlib import Path

import tracecite
from tracecite.cli import main


def test_skills_install_replaces_copies_in_agents_skills(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    stale = tmp_path / ".agents" / "skills" / "using-tracecite" / "stale.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("old copy", encoding="utf-8")

    assert main(["skills", "install"]) == 0

    bundled = Path(tracecite.__file__).parent / "skills"
    for name in (
        "using-tracecite",
        "writing-evidence-backed-reports",
        "routing-documentation-source-links",
    ):
        source_dir = bundled / name
        target_dir = tmp_path / ".agents" / "skills" / name
        for source_file in sorted(p for p in source_dir.rglob("*") if p.is_file()):
            installed = target_dir / source_file.relative_to(source_dir)
            assert installed.read_bytes() == source_file.read_bytes()
        skill_text = (target_dir / "SKILL.md").read_text(encoding="utf-8")
        for ref in re.findall(r"`(references/[^`]+)`", skill_text):
            assert (target_dir / ref).is_file()
    assert not stale.exists()
