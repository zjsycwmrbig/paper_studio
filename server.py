#!/usr/bin/env python3
"""Generalized Multi-Project Paper Studio web server.

Supports multiple paper projects & templates, sentence-level authoring,
single & multi-block commenting, 6-state review tracking, AI revision prompt
export, version snapshots/diff/rollback, Git sync, and live PDF compilation.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import mimetypes
import os
import re
import signal
import subprocess
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

STUDIO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(STUDIO_ROOT / "tools"))

from compiler import compile_project_to_pdf, sync_project_assets
from project_manager import (
    create_project,
    list_projects,
    load_project_config,
    resolve_project_dir,
)
from template_registry import get_template, list_templates
from version_store import (
    create_snapshot,
    diff_version,
    list_versions,
    load_jsonl,
    rollback_version,
    save_jsonl,
)

WEB_DIR = STUDIO_ROOT / "web"
PID_FILE = STUDIO_ROOT / ".studio.pid"
COMPILE_LOCK = threading.Lock()
DATA_LOCK = threading.Lock()
GIT_LOCK = threading.Lock()
DEFAULT_PROJECT_ID: str | None = None

VALID_REVIEW_STATUSES = {"unreviewed", "reviewed", "changed", "deferred", "wait_exp", "needs_fix"}


def _comments_path(pdir: Path) -> Path:
    return pdir / "comments.json"


def _group_comments_path(pdir: Path) -> Path:
    return pdir / "group_comments.json"


def _reviews_path(pdir: Path) -> Path:
    return pdir / "review_status.json"


def _last_build_path(pdir: Path) -> Path:
    return pdir / "build" / "last-build.json"


def load_comments(pdir: Path) -> dict[str, dict[str, Any]]:
    cp = _comments_path(pdir)
    if not cp.exists():
        return {}
    try:
        return json.loads(cp.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_comments(pdir: Path, data: dict[str, dict[str, Any]]) -> None:
    cp = _comments_path(pdir)
    tmp = cp.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(cp)


def load_group_comments(pdir: Path) -> list[dict[str, Any]]:
    gp = _group_comments_path(pdir)
    if not gp.exists():
        return []
    try:
        data = json.loads(gp.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_group_comments(pdir: Path, data: list[dict[str, Any]]) -> None:
    gp = _group_comments_path(pdir)
    tmp = gp.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(gp)


def load_reviews(pdir: Path) -> dict[str, dict[str, Any]]:
    rp = _reviews_path(pdir)
    if not rp.exists():
        return {}
    try:
        raw = json.loads(rp.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for k, v in raw.items():
            if not isinstance(v, dict):
                continue
            st = str(v.get("status") or ("reviewed" if v.get("reviewed") else "")).strip()
            ack_sha = str(v.get("ack_sha") or "").strip()
            if st in VALID_REVIEW_STATUSES and (st != "unreviewed" or ack_sha):
                out[k] = {
                    "status": st,
                    "reviewed": st == "reviewed",
                    "ack_sha": ack_sha,
                    "updated_at": v.get("updated_at", ""),
                }
        return out
    except Exception:
        return {}


def save_reviews(pdir: Path, data: dict[str, dict[str, Any]]) -> None:
    rp = _reviews_path(pdir)
    tmp = rp.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(rp)


def load_last_build(pdir: Path) -> dict[str, Any]:
    lb = _last_build_path(pdir)
    if not lb.exists():
        return {"ok": False, "pages": 0, "timestamp": None}
    try:
        return json.loads(lb.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "pages": 0, "timestamp": None}


def _find_git_root(start: Path) -> Path | None:
    cur = start.resolve()
    for p in (cur, *cur.parents):
        if (p / ".git").exists():
            return p
    return None


def _run_git(cwd: Path, args: list[str], timeout: int = 25, http11: bool = False) -> subprocess.CompletedProcess[str]:
    cmd = ["git"]
    if http11:
        cmd.extend(["-c", "http.version=HTTP/1.1"])
    cmd.extend(["-C", str(cwd), *args])
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)


def _block_content_sig(b: dict[str, Any]) -> tuple[Any, ...]:
    return (
        b.get("type", ""),
        b.get("para_id", ""),
        b.get("latex", ""),
        b.get("plain_text", ""),
        b.get("gist", ""),
        tuple(b.get("citations") or []),
    )


def compute_latest_jsonl_diff(pdir: Path, current_blocks: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare live paper.jsonl against the previous Git revision if inside a Git repo."""
    empty = {"base_sha": "", "latest_sha": "", "latest_subject": "", "is_dirty": False, "blocks": {}}
    git_root = _find_git_root(pdir)
    if git_root is None:
        return empty
    jsonl_path = pdir / "paper.jsonl"
    try:
        rel = jsonl_path.resolve().relative_to(git_root).as_posix()
        log = _run_git(git_root, ["log", "-n", "2", "--format=%h\t%s", "--", rel], timeout=8)
        if log.returncode != 0:
            return empty
        commits = [ln.split("\t", 1) for ln in log.stdout.splitlines() if "\t" in ln]
        if not commits:
            return empty
        head_sha, head_subj = commits[0]
        live_raw = jsonl_path.read_text(encoding="utf-8") if jsonl_path.exists() else ""
        head_show = _run_git(git_root, ["show", f"{head_sha}:{rel}"], timeout=8)
        head_raw = head_show.stdout if head_show.returncode == 0 else ""

        is_dirty = bool(head_raw) and (live_raw != head_raw)
        if is_dirty:
            base_sha = head_sha
            base_raw = head_raw
            latest_sha = "dirty:" + hashlib.sha256(live_raw.encode("utf-8")).hexdigest()[:8]
            latest_subject = "本地未提交改动"
        else:
            if len(commits) < 2:
                return {"base_sha": "", "latest_sha": head_sha, "latest_subject": head_subj, "is_dirty": False, "blocks": {}}
            base_sha = commits[1][0]
            base_show = _run_git(git_root, ["show", f"{base_sha}:{rel}"], timeout=8)
            if base_show.returncode != 0:
                return empty
            base_raw = base_show.stdout
            latest_sha = head_sha
            latest_subject = head_subj

        old_blocks = [json.loads(ln) for ln in base_raw.splitlines() if ln.strip()]
        old_map = {b.get("id"): b for b in old_blocks if b.get("id")}
        changed: dict[str, dict[str, Any]] = {}
        for nb in current_blocks:
            bid = nb.get("id")
            if not bid:
                continue
            ob = old_map.get(bid)
            if ob is None:
                changed[bid] = {"kind": "added", "prev_plain": "", "prev_latex": "", "prev_gist": ""}
            elif _block_content_sig(ob) != _block_content_sig(nb):
                changed[bid] = {
                    "kind": "modified",
                    "prev_plain": ob.get("plain_text", ""),
                    "prev_latex": ob.get("latex", ""),
                    "prev_gist": ob.get("gist", ""),
                }
        return {
            "base_sha": base_sha,
            "latest_sha": latest_sha,
            "latest_subject": latest_subject,
            "is_dirty": is_dirty,
            "blocks": changed,
        }
    except Exception:
        return empty


def get_git_head_info(pdir: Path) -> dict[str, str]:
    git_root = _find_git_root(pdir)
    if git_root is None:
        return {"branch": "", "sha": "", "subject": "", "date": ""}
    try:
        br = _run_git(git_root, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=5)
        log = _run_git(git_root, ["log", "-1", "--format=%h\t%s\t%ci"], timeout=5)
        if br.returncode == 0 and log.returncode == 0:
            parts = log.stdout.strip().split("\t", 2)
            return {
                "branch": br.stdout.strip(),
                "sha": parts[0] if len(parts) > 0 else "",
                "subject": parts[1] if len(parts) > 1 else "",
                "date": parts[2] if len(parts) > 2 else "",
            }
    except Exception:
        pass
    return {"branch": "", "sha": "", "subject": "", "date": ""}


def git_pull_latest(pdir: Path, remote: str = "origin", max_fetch_retries: int = 3) -> dict[str, Any]:
    git_root = _find_git_root(pdir)
    if git_root is None:
        return {"ok": False, "error": "当前目录未初始化 Git 仓库。"}
    before = get_git_head_info(pdir)
    branch = before.get("branch") or "main"
    if branch == "HEAD":
        return {"ok": False, "error": "当前处于 detached HEAD 状态，请先切回目标分支后再拉取。"}

    fetch_err = ""
    fetched = False
    for _ in range(max_fetch_retries):
        try:
            res = _run_git(git_root, ["fetch", remote, branch], timeout=25, http11=True)
            if res.returncode == 0:
                fetched = True
                break
            fetch_err = (res.stderr or res.stdout or "").strip()
        except subprocess.TimeoutExpired:
            fetch_err = "连接远端仓库超时"
    if not fetched:
        return {"ok": False, "error": f"git fetch 失败：{fetch_err}", "before": before}

    upstream = f"{remote}/{branch}"
    cnt = _run_git(git_root, ["rev-list", "--left-right", "--count", f"HEAD...{upstream}"], timeout=10)
    if cnt.returncode != 0:
        return {"ok": False, "error": f"无法比对远端分支 {upstream}", "before": before}
    parts = cnt.stdout.strip().split()
    ahead = int(parts[0]) if len(parts) >= 1 else 0
    behind = int(parts[1]) if len(parts) >= 2 else 0

    if behind == 0:
        return {
            "ok": True,
            "updated": False,
            "status": "up_to_date",
            "branch": branch,
            "ahead": ahead,
            "behind": 0,
            "before": before,
            "after": before,
            "pulled_commits": [],
            "changed_files": [],
            "jsonl_changed": False,
            "ui_changed": False,
            "server_changed": False,
        }

    log_res = _run_git(git_root, ["log", "--format=%h\t%s", f"HEAD..{upstream}"], timeout=10)
    pulled_commits = [
        {"sha": ln.split("\t", 1)[0], "subject": ln.split("\t", 1)[1]}
        for ln in log_res.stdout.splitlines()
        if "\t" in ln
    ] if log_res.returncode == 0 else []

    diff_res = _run_git(git_root, ["diff", "--name-only", f"HEAD..{upstream}"], timeout=10)
    changed_files = [x.strip() for x in diff_res.stdout.splitlines() if x.strip()] if diff_res.returncode == 0 else []

    merge_args = ["merge", "--ff-only", upstream] if ahead == 0 else ["merge", "--no-edit", upstream]
    mres = _run_git(git_root, merge_args, timeout=20)
    if mres.returncode != 0:
        if (git_root / ".git" / "MERGE_HEAD").exists():
            _run_git(git_root, ["merge", "--abort"], timeout=10)
        return {
            "ok": False,
            "error": f"合并 {upstream} 失败：{(mres.stderr or mres.stdout).strip()}",
            "before": before,
            "behind": behind,
        }

    after = get_git_head_info(pdir)
    return {
        "ok": True,
        "updated": True,
        "status": "updated",
        "branch": branch,
        "ahead": ahead,
        "behind": behind,
        "before": before,
        "after": after,
        "pulled_commits": pulled_commits,
        "changed_files": changed_files,
        "jsonl_changed": any(f.endswith("paper.jsonl") for f in changed_files),
        "ui_changed": any("web/" in f for f in changed_files),
        "server_changed": any(f.endswith("server.py") for f in changed_files),
    }


class PaperStudioHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        sys.stderr.write(f"[{ts}] {self.address_string()} {fmt % args}\n")

    def _send_json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, path: Path, content_type: str | None = None, inline: bool = True) -> None:
        if not path.exists() or not path.is_file():
            self._send_json({"error": f"File not found: {path.name}"}, status=404)
            return
        data = path.read_bytes()
        ctype = content_type or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if inline and ctype == "application/pdf":
            self.send_header("Content-Disposition", f'inline; filename="{path.name}"')
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def _resolve_req_project(self, qs: dict[str, list[str]], body: dict[str, Any] | None = None) -> Path:
        pid = (qs.get("project") or [""])[0].strip()
        if not pid and isinstance(body, dict):
            pid = str(body.get("project") or "").strip()
        if not pid:
            pid = DEFAULT_PROJECT_ID or ""
        return resolve_project_dir(pid or None)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            self._send_file(WEB_DIR / "index.html", "text/html; charset=utf-8")
            return

        if path == "/api/templates":
            self._send_json({"templates": list_templates()})
            return

        if path == "/api/projects":
            with DATA_LOCK:
                projs = list_projects()
            self._send_json({"projects": projs, "default_project": DEFAULT_PROJECT_ID or (projs[0]["id"] if projs else "")})
            return

        try:
            pdir = self._resolve_req_project(qs)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=404)
            return

        jsonl_path = pdir / "paper.jsonl"
        build_dir = pdir / "build"
        rendered_dir = pdir / "rendered_figs"

        if path == "/api/paper":
            with DATA_LOCK:
                cfg = load_project_config(pdir)
                tpl = get_template(cfg["template"])
                sync_project_assets(pdir, tpl)
                blocks = load_jsonl(jsonl_path)
                comments = load_comments(pdir)
                group_comments = load_group_comments(pdir)
                reviews = load_reviews(pdir)
                build_info = load_last_build(pdir)
                versions = list_versions(pdir)
                git_info = get_git_head_info(pdir)
                latest_diff = compute_latest_jsonl_diff(pdir, blocks)
                all_projects = list_projects()
                all_templates = list_templates()
            self._send_json({
                "project": cfg,
                "template": tpl,
                "projects": all_projects,
                "templates": all_templates,
                "jsonl_path": str(jsonl_path),
                "blocks": blocks,
                "comments": comments,
                "group_comments": group_comments,
                "reviews": reviews,
                "latest_diff": latest_diff,
                "build": build_info,
                "version_count": len(versions),
                "latest_version": versions[0] if versions else None,
                "git": git_info,
            })
            return

        if path == "/api/git/status":
            self._send_json({"ok": True, "git": get_git_head_info(pdir)})
            return

        if path == "/api/versions":
            with DATA_LOCK:
                versions = list_versions(pdir)
            self._send_json({"versions": versions})
            return

        if path == "/api/versions/diff":
            vid = (qs.get("version_id") or [""])[0]
            if not vid:
                self._send_json({"error": "missing version_id"}, status=400)
                return
            try:
                with DATA_LOCK:
                    res = diff_version(pdir, vid)
                self._send_json(res)
            except KeyError as exc:
                self._send_json({"error": str(exc)}, status=404)
            return

        if path == "/api/build/status":
            self._send_json(load_last_build(pdir))
            return

        if path == "/api/pdf":
            self._send_file(build_dir / "main.pdf", "application/pdf", inline=True)
            return

        if path == "/api/jsonl/download":
            self._send_file(jsonl_path, "application/x-ndjson; charset=utf-8", inline=False)
            return

        if path.startswith("/rendered_figs/"):
            fname = Path(path).name
            if not re.fullmatch(r"[A-Za-z0-9_.\-]+", fname):
                self._send_json({"error": "invalid filename"}, status=400)
                return
            self._send_file(rendered_dir / fname)
            return

        if path.startswith("/fig_pdf/"):
            fname = Path(path).name
            if not re.fullmatch(r"[A-Za-z0-9_.\-]+", fname):
                self._send_json({"error": "invalid filename"}, status=400)
                return
            self._send_file(build_dir / "figures" / fname, "application/pdf", inline=True)
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_json({"error": f"Invalid JSON body: {exc}"}, status=400)
            return

        if path == "/api/projects/create":
            pid = str(body.get("project_id") or "").strip()
            tid = str(body.get("template_id") or "").strip()
            display_name = str(body.get("name") or "").strip() or None
            title = str(body.get("title") or "").strip() or None
            if not pid or not tid:
                self._send_json({"error": "missing project_id or template_id"}, status=400)
                return
            try:
                with DATA_LOCK:
                    info = create_project(pid, tid, display_name=display_name, title=title)
                    projs = list_projects()
                self._send_json({"ok": True, "project": info, "projects": projs})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400)
            return

        try:
            pdir = self._resolve_req_project(qs, body)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=404)
            return

        jsonl_path = pdir / "paper.jsonl"

        if path == "/api/comments":
            bid = str(body.get("block_id", "")).strip()
            text = str(body.get("comment", "")).strip()
            if not bid:
                self._send_json({"error": "missing block_id"}, status=400)
                return
            with DATA_LOCK:
                comments = load_comments(pdir)
                if not text:
                    comments.pop(bid, None)
                else:
                    comments[bid] = {
                        "comment": text,
                        "updated_at": datetime.now().isoformat(timespec="seconds"),
                    }
                save_comments(pdir, comments)
            self._send_json({"ok": True, "comments": comments})
            return

        if path == "/api/comments/clear":
            with DATA_LOCK:
                save_comments(pdir, {})
                save_group_comments(pdir, [])
            self._send_json({"ok": True, "comments": {}, "group_comments": []})
            return

        if path == "/api/group_comments":
            raw_ids = body.get("block_ids")
            ids = [str(x).strip() for x in raw_ids if str(x).strip()] if isinstance(raw_ids, list) else []
            text = str(body.get("comment", "")).strip()
            gc_id = str(body.get("id", "")).strip()
            if not ids:
                self._send_json({"error": "missing block_ids"}, status=400)
                return
            now_iso = datetime.now().isoformat(timespec="seconds")
            with DATA_LOCK:
                gcs = load_group_comments(pdir)
                if not text:
                    if gc_id:
                        gcs = [g for g in gcs if g.get("id") != gc_id]
                else:
                    seen_ids: list[str] = []
                    for x in ids:
                        if x not in seen_ids:
                            seen_ids.append(x)
                    existing = next((g for g in gcs if gc_id and g.get("id") == gc_id), None)
                    if existing is not None:
                        existing["block_ids"] = seen_ids
                        existing["comment"] = text
                        existing["updated_at"] = now_iso
                    else:
                        new_id = gc_id or f"GC-{datetime.now().strftime('%H%M%S')}-{len(gcs)+1}"
                        gcs.append({
                            "id": new_id,
                            "block_ids": seen_ids,
                            "comment": text,
                            "updated_at": now_iso,
                        })
                save_group_comments(pdir, gcs)
            self._send_json({"ok": True, "group_comments": gcs})
            return

        if path == "/api/group_comments/delete":
            gc_id = str(body.get("id", "")).strip()
            if not gc_id:
                self._send_json({"error": "missing id"}, status=400)
                return
            with DATA_LOCK:
                gcs = [g for g in load_group_comments(pdir) if g.get("id") != gc_id]
                save_group_comments(pdir, gcs)
            self._send_json({"ok": True, "group_comments": gcs})
            return

        if path == "/api/reviews":
            raw_ids = body.get("block_ids")
            if isinstance(raw_ids, list):
                ids = [str(x).strip() for x in raw_ids if str(x).strip()]
            else:
                single = str(body.get("block_id", "")).strip()
                ids = [single] if single else []
            if not ids:
                self._send_json({"error": "missing block_id or block_ids"}, status=400)
                return
            status_val = str(body.get("status", "")).strip()
            if not status_val:
                status_val = "reviewed" if bool(body.get("reviewed", True)) else "unreviewed"
            if status_val not in VALID_REVIEW_STATUSES:
                self._send_json({"error": f"invalid status: {status_val}"}, status=400)
                return
            now_iso = datetime.now().isoformat(timespec="seconds")
            ack_sha = str(body.get("ack_sha", "")).strip()
            with DATA_LOCK:
                blocks = load_jsonl(jsonl_path)
                latest_diff = compute_latest_jsonl_diff(pdir, blocks)
                cur_sha = ack_sha or latest_diff.get("latest_sha", "")
                diff_ids = set((latest_diff.get("blocks") or {}).keys())
                reviews = load_reviews(pdir)
                for bid in ids:
                    if status_val == "unreviewed":
                        if bid in diff_ids and cur_sha:
                            reviews[bid] = {
                                "status": "unreviewed",
                                "reviewed": False,
                                "ack_sha": cur_sha,
                                "updated_at": now_iso,
                            }
                        else:
                            reviews.pop(bid, None)
                    else:
                        reviews[bid] = {
                            "status": status_val,
                            "reviewed": status_val == "reviewed",
                            "ack_sha": cur_sha,
                            "updated_at": now_iso,
                        }
                save_reviews(pdir, reviews)
            self._send_json({"ok": True, "reviews": reviews})
            return

        if path == "/api/compile":
            with COMPILE_LOCK:
                res = compile_project_to_pdf(pdir)
            self._send_json(res, status=200 if res.get("ok") else 500)
            return

        if path == "/api/git/pull":
            with GIT_LOCK:
                pull_res = git_pull_latest(pdir)
            if not pull_res.get("ok"):
                self._send_json(pull_res, status=500)
                return
            with DATA_LOCK:
                blocks = load_jsonl(jsonl_path)
                comments = load_comments(pdir)
                group_comments = load_group_comments(pdir)
                reviews = load_reviews(pdir)
                build_info = load_last_build(pdir)
                versions = list_versions(pdir)
                latest_diff = compute_latest_jsonl_diff(pdir, blocks)
            pull_res.update({
                "blocks": blocks,
                "comments": comments,
                "group_comments": group_comments,
                "reviews": reviews,
                "latest_diff": latest_diff,
                "build": build_info,
                "versions": versions,
            })
            self._send_json(pull_res)
            return

        if path == "/api/versions/snapshot":
            msg = str(body.get("message", "")).strip() or "网页端手动快照"
            with DATA_LOCK:
                entry = create_snapshot(pdir, message=msg, author="web")
                versions = list_versions(pdir)
            self._send_json({"ok": True, "snapshot": entry, "versions": versions})
            return

        if path == "/api/versions/rollback":
            vid = str(body.get("version_id", "")).strip()
            if not vid:
                self._send_json({"error": "missing version_id"}, status=400)
                return
            try:
                with DATA_LOCK:
                    res = rollback_version(pdir, vid)
                    versions = list_versions(pdir)
                    blocks = load_jsonl(jsonl_path)
                    latest_diff = compute_latest_jsonl_diff(pdir, blocks)
                self._send_json({"ok": True, "rollback": res, "versions": versions, "blocks": blocks, "latest_diff": latest_diff})
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=400)
            return

        if path == "/api/block/update":
            bid = str(body.get("id", "")).strip()
            updated = body.get("block")
            snap_msg = str(body.get("message", "")).strip() or f"网页端编辑块 {bid}"
            if not bid or not isinstance(updated, dict):
                self._send_json({"error": "missing id or block object"}, status=400)
                return
            with DATA_LOCK:
                blocks = load_jsonl(jsonl_path)
                idx = next((i for i, b in enumerate(blocks) if b.get("id") == bid), None)
                if idx is None:
                    self._send_json({"error": f"Block not found: {bid}"}, status=404)
                    return
                create_snapshot(pdir, message=f"auto-backup before editing {bid}", author="web-auto")
                plain = str(updated.get("plain_text") or "")
                meta = dict(updated.get("meta") or {})
                meta["zh_chars"] = len(re.findall(r"[\u4e00-\u9fff]", plain))
                updated["meta"] = meta
                blocks[idx] = updated
                save_jsonl(blocks, jsonl_path)
                snap = create_snapshot(pdir, message=snap_msg, author="web-edit")
                latest_diff = compute_latest_jsonl_diff(pdir, blocks)
            self._send_json({"ok": True, "snapshot": snap, "block": updated, "latest_diff": latest_diff})
            return

        self._send_json({"error": "Not found"}, status=404)


def _cleanup_pid() -> None:
    try:
        if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip().startswith(f"{os.getpid()}:"):
            PID_FILE.unlink()
    except OSError:
        pass


def main() -> None:
    global DEFAULT_PROJECT_ID
    parser = argparse.ArgumentParser(description="Run Paper Studio web server in foreground.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--project", default=None, help="Default project ID to open")
    args = parser.parse_args()

    pdir = resolve_project_dir(args.project)
    DEFAULT_PROJECT_ID = pdir.name
    cfg = load_project_config(pdir)
    sync_project_assets(pdir, get_template(cfg["template"]))

    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((args.host, args.port), PaperStudioHandler)

    PID_FILE.write_text(f"{os.getpid()}:{args.port}\n", encoding="utf-8")
    atexit.register(_cleanup_pid)

    def _handle_stop(_signum: int, _frame: Any) -> None:
        print("\nStopping Paper Studio...", flush=True)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    print(
        f"Paper Studio running in FOREGROUND at http://127.0.0.1:{args.port} "
        f"(project={DEFAULT_PROJECT_ID}, PID={os.getpid()})",
        flush=True,
    )
    print("Press Ctrl+C to stop, or run './studio stop' in another terminal.", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        _cleanup_pid()
        print("Paper Studio stopped.", flush=True)


if __name__ == "__main__":
    main()
