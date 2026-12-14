#!/usr/bin/env python3
"""Immutable version snapshot and rollback manager for any Paper Studio project."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any


STUDIO_ROOT = Path(__file__).resolve().parent.parent


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    if not path.exists():
        return blocks
    with path.open("r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            s = line.strip()
            if not s:
                continue
            try:
                blocks.append(json.loads(s))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
    return blocks


def save_jsonl(blocks: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        for idx, blk in enumerate(blocks, 1):
            blk_out = dict(blk)
            blk_out["order"] = idx
            f.write(json.dumps(blk_out, ensure_ascii=False) + "\n")
    tmp.replace(path)


def count_stats(blocks: list[dict[str, Any]]) -> dict[str, int]:
    zh = 0
    en_words = 0
    figs = 0
    tabs = 0
    refs = 0
    for b in blocks:
        txt = b.get("plain_text") or ""
        zh += len(re.findall(r"[\u4e00-\u9fff]", txt))
        en_words += len(re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", txt))
        t = b.get("type")
        if t == "figure":
            figs += 1
        elif t == "table":
            tabs += 1
        elif t == "bibitem":
            refs += 1
    return {
        "blocks": len(blocks),
        "zh_chars": zh,
        "en_words": en_words,
        "figures": figs,
        "tables": tabs,
        "references": refs,
    }


def _versions_dir(project_dir: Path) -> Path:
    return project_dir / "versions"


def _manifest_path(project_dir: Path) -> Path:
    return _versions_dir(project_dir) / "manifest.json"


def _paper_jsonl(project_dir: Path) -> Path:
    return project_dir / "paper.jsonl"


def load_manifest(project_dir: Path) -> list[dict[str, Any]]:
    mp = _manifest_path(project_dir)
    if not mp.exists():
        return []
    with mp.open("r", encoding="utf-8") as f:
        return json.load(f)


def _save_manifest(project_dir: Path, items: list[dict[str, Any]]) -> None:
    vdir = _versions_dir(project_dir)
    vdir.mkdir(parents=True, exist_ok=True)
    mp = _manifest_path(project_dir)
    tmp = mp.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(mp)


def create_snapshot(
    project_dir: Path,
    message: str = "manual snapshot",
    author: str = "user",
) -> dict[str, Any]:
    jsonl = _paper_jsonl(project_dir)
    if not jsonl.exists():
        raise FileNotFoundError(f"{jsonl} does not exist")
    vdir = _versions_dir(project_dir)
    vdir.mkdir(parents=True, exist_ok=True)
    items = load_manifest(project_dir)
    cur_hash = _sha256(jsonl)
    blocks = load_jsonl(jsonl)
    stats = count_stats(blocks)

    next_num = len(items) + 1
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    version_id = f"v{next_num:03d}_{ts}"
    filename = f"{version_id}.jsonl"
    dst = vdir / filename
    shutil.copy2(jsonl, dst)

    entry = {
        "version_id": version_id,
        "filename": filename,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "message": message.strip() or "snapshot",
        "author": author,
        "sha256": cur_hash,
        **stats,
    }
    items.append(entry)
    _save_manifest(project_dir, items)
    return entry


def list_versions(project_dir: Path) -> list[dict[str, Any]]:
    items = load_manifest(project_dir)
    jsonl = _paper_jsonl(project_dir)
    cur_hash = _sha256(jsonl) if jsonl.exists() else ""
    out = []
    for it in reversed(items):
        row = dict(it)
        row["is_current_hash"] = row.get("sha256") == cur_hash
        out.append(row)
    return out


def diff_version(project_dir: Path, version_id: str) -> dict[str, Any]:
    items = {it["version_id"]: it for it in load_manifest(project_dir)}
    if version_id not in items:
        raise KeyError(f"Unknown version_id: {version_id}")
    snap_path = _versions_dir(project_dir) / items[version_id]["filename"]
    old_blocks = load_jsonl(snap_path)
    new_blocks = load_jsonl(_paper_jsonl(project_dir))

    old_map = {b["id"]: b for b in old_blocks if "id" in b}
    new_map = {b["id"]: b for b in new_blocks if "id" in b}

    old_ids = [b["id"] for b in old_blocks if "id" in b]
    new_ids = [b["id"] for b in new_blocks if "id" in b]

    added = [bid for bid in new_ids if bid not in old_map]
    removed = [bid for bid in old_ids if bid not in new_map]
    changed = []
    for bid in new_ids:
        if bid in old_map:
            ob, nb = old_map[bid], new_map[bid]
            o_cmp = {k: v for k, v in ob.items() if k != "order"}
            n_cmp = {k: v for k, v in nb.items() if k != "order"}
            if o_cmp != n_cmp:
                o_lines = (ob.get("latex") or ob.get("plain_text") or "").splitlines()
                n_lines = (nb.get("latex") or nb.get("plain_text") or "").splitlines()
                udiff = "\n".join(
                    difflib.unified_diff(
                        o_lines,
                        n_lines,
                        fromfile=f"{version_id}:{bid}",
                        tofile=f"current:{bid}",
                        lineterm="",
                    )
                )
                changed.append({
                    "id": bid,
                    "title": nb.get("title") or nb.get("gist") or bid,
                    "diff": udiff or "(metadata/outline changed)",
                })

    return {
        "version_id": version_id,
        "added": added,
        "removed": removed,
        "changed": changed,
        "identical": not added and not removed and not changed and old_ids == new_ids,
        "order_changed": (old_ids != new_ids) and not added and not removed,
    }


def rollback_version(project_dir: Path, version_id: str) -> dict[str, Any]:
    items = {it["version_id"]: it for it in load_manifest(project_dir)}
    if version_id not in items:
        raise KeyError(f"Unknown version_id: {version_id}")
    snap_path = _versions_dir(project_dir) / items[version_id]["filename"]
    if not snap_path.exists():
        raise FileNotFoundError(f"Snapshot file missing: {snap_path}")

    jsonl = _paper_jsonl(project_dir)
    manifest = load_manifest(project_dir)
    cur_hash = _sha256(jsonl) if jsonl.exists() else ""
    backup_entry = None
    if jsonl.exists() and (not manifest or manifest[-1]["sha256"] != cur_hash):
        backup_entry = create_snapshot(
            project_dir,
            message=f"auto-backup before rollback to {version_id}",
            author="system",
        )

    shutil.copy2(snap_path, jsonl)
    restored_entry = create_snapshot(
        project_dir,
        message=f"rollback to {version_id} ({items[version_id].get('message', '')})",
        author="rollback",
    )
    return {
        "rolled_back_to": version_id,
        "backup_snapshot": backup_entry,
        "new_snapshot": restored_entry,
    }
