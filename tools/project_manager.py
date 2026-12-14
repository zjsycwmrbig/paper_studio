#!/usr/bin/env python3
"""Multi-project discovery, metadata management, and scaffolding for Paper Studio."""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from template_registry import STUDIO_ROOT, get_template
from version_store import count_stats, create_snapshot, load_jsonl, save_jsonl


PROJECTS_DIR = STUDIO_ROOT / "projects"
CONFIG_FILENAME = "paper_studio.json"


def sanitize_project_id(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_\-]+", "_", name.strip()).strip("_-")
    if not cleaned:
        raise ValueError("Project name must contain letters, digits, '_' or '-'.")
    return cleaned


def project_dir_for(project_id: str) -> Path:
    pid = sanitize_project_id(project_id)
    return PROJECTS_DIR / pid


def load_project_config(project_dir: Path) -> dict[str, Any]:
    cfg_path = project_dir / CONFIG_FILENAME
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    else:
        cfg = {
            "id": project_dir.name,
            "name": project_dir.name,
            "template": "cn_journal_dzxb",
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "guide_docs": [],
        }
    cfg.setdefault("id", project_dir.name)
    cfg.setdefault("name", project_dir.name)
    cfg.setdefault("template", "cn_journal_dzxb")
    cfg.setdefault("guide_docs", [])
    return cfg


def save_project_config(project_dir: Path, cfg: dict[str, Any]) -> None:
    cfg_path = project_dir / CONFIG_FILENAME
    tmp = cfg_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(cfg_path)


def list_projects() -> list[dict[str, Any]]:
    """List all paper projects in projects/ sorted by name."""
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    out: list[dict[str, Any]] = []
    for pdir in sorted(PROJECTS_DIR.iterdir()):
        if not pdir.is_dir() or pdir.name.startswith("."):
            continue
        if not (pdir / "paper.jsonl").exists() and not (pdir / CONFIG_FILENAME).exists():
            continue
        cfg = load_project_config(pdir)
        blocks = load_jsonl(pdir / "paper.jsonl")
        stats = count_stats(blocks)
        last_build_path = pdir / "build" / "last-build.json"
        last_build = None
        if last_build_path.exists():
            try:
                last_build = json.loads(last_build_path.read_text(encoding="utf-8"))
            except Exception:
                last_build = None
        out.append({
            **cfg,
            "path": str(pdir),
            "stats": stats,
            "last_build_ok": bool(last_build.get("ok")) if isinstance(last_build, dict) else False,
            "last_build_pages": last_build.get("pages", 0) if isinstance(last_build, dict) else 0,
        })
    return out


def resolve_project_dir(project_id: str | None = None) -> Path:
    """Resolve requested project_id, or pick the first available project."""
    if project_id:
        pdir = project_dir_for(project_id)
        if not pdir.exists():
            raise FileNotFoundError(f"Project not found: {project_id}")
        return pdir
    projects = list_projects()
    if projects:
        return Path(projects[0]["path"])
    # Auto-bootstrap a default demo project if projects/ is empty
    info = create_project(
        project_id="demo_cn_journal",
        template_id="cn_journal_dzxb",
        display_name="示例论文（中文期刊双语摘要）",
    )
    return Path(info["path"])


def create_project(
    project_id: str,
    template_id: str,
    display_name: str | None = None,
    title: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Scaffold a brand-new Paper Studio project from a registered template."""
    pid = sanitize_project_id(project_id)
    tpl = get_template(template_id)
    tdir = Path(tpl["dir"])
    pdir = PROJECTS_DIR / pid

    if pdir.exists() and not overwrite:
        raise FileExistsError(f"Project '{pid}' already exists at {pdir}")

    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "figures").mkdir(exist_ok=True)
    (pdir / "rendered_figs").mkdir(exist_ok=True)
    (pdir / "build").mkdir(exist_ok=True)
    (pdir / "versions").mkdir(exist_ok=True)

    # Copy style file into project root so user can customize style per project
    style_name = tpl.get("style_file", "style.sty")
    style_src = tdir / style_name
    if style_src.exists():
        shutil.copy2(style_src, pdir / style_name)

    # Load starter.jsonl and optionally customize title
    starter_path = tdir / "starter.jsonl"
    blocks = load_jsonl(starter_path) if starter_path.exists() else []
    if title:
        for b in blocks:
            if b.get("type") in ("title_cn", "title"):
                b["plain_text"] = title
                if b.get("type") == "title_cn":
                    b["latex"] = f"\\CNtitle{{{title}}}"
                else:
                    b["latex"] = f"\\PaperTitle{{{title}}}"
                break

    save_jsonl(blocks, pdir / "paper.jsonl")

    # Initialize empty review/comment state files
    (pdir / "comments.json").write_text("{}\n", encoding="utf-8")
    (pdir / "group_comments.json").write_text("[]\n", encoding="utf-8")
    (pdir / "review_status.json").write_text("{}\n", encoding="utf-8")

    cfg = {
        "id": pid,
        "name": (display_name or title or pid).strip(),
        "template": template_id,
        "template_name": tpl.get("name", template_id),
        "language": tpl.get("language", "zh"),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "guide_docs": list(tpl.get("prompt_guide_docs") or []),
    }
    save_project_config(pdir, cfg)

    # Create initial v001 snapshot
    create_snapshot(pdir, message=f"init from template {template_id}", author="system")

    return {**cfg, "path": str(pdir), "stats": count_stats(blocks)}
