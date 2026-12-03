"""Check published entry points and documentation references without API calls."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def test_published_document_links_resolve():
    documents = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
    for document in documents:
        content = document.read_text(encoding="utf-8")
        for target in re.findall(r"\]\(([^)]+)\)", content):
            if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith("#"):
                continue
            path = target.split("#", 1)[0]
            assert (document.parent / path).is_file(), f"{document.name}: {target}"


def test_readme_quick_start_entry_points_exist():
    content = (ROOT / "README.md").read_text(encoding="utf-8")
    modules = re.findall(r"python -m ([a-zA-Z_][\w.]*)", content)
    assert modules, "Quick start must contain a runnable Python module"
    for module in modules:
        assert (ROOT / (module.replace(".", "/") + ".py")).is_file()
    assert (ROOT / "启动拾光.cmd").is_file()


def test_v02_design_document_preserves_approved_source():
    import hashlib

    document = ROOT / "docs/V0.2开发设计文档.md"
    data = document.read_bytes()
    assert hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() == "4036a8a0a2d340763f4d239079a72da1ba87f72b1c3499b7b3e0794f4b5f5451"
    content = data.decode("utf-8")
    assert content.startswith("# 拾光 · 小说写作助手 V0.2 开发设计文档")
    assert re.findall(r"^## (\d+)\. ", content, re.MULTILINE) == [
        str(number) for number in range(1, 14)
    ]
    assert re.findall(r"^### (P[1-5])：", content, re.MULTILINE) == [
        "P1", "P2", "P3", "P4", "P5"
    ]
    assert "docs/V0.2开发设计文档.md" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_p1_release_notes_cover_scope_validation_and_release_policy():
    content = (ROOT / "docs/V0.2-P1版本说明.md").read_text(encoding="utf-8")
    for term in ("v0.2.0-p1", "8135d0a", "112", "源代码", "旧项目无需迁移", "GitHub Release", "预发布", "P2", "P5"):
        assert term in content
    assert "docs/V0.2-P1版本说明.md" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_p2_release_documents_migration_and_review_limits():
    content=(ROOT/'docs/V0.2-P2版本说明.md').read_text(encoding='utf-8')
    for term in ('v0.2.0-p2','v1','v2','备份','两轮','步骤边界','不调用真实模型','源代码'):
        assert term in content
