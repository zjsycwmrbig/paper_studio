#!/usr/bin/env python3
"""Generalized compiler: paper.jsonl -> Template LaTeX -> 2-pass PDF + diagnostics."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from project_manager import load_project_config, resolve_project_dir
from template_registry import get_template, reconstruct_project_latex
from version_store import load_jsonl


def _render_pdf_to_png(pdf_path: Path, png_path: Path, dpi: int = 180) -> bool:
    """Render page 1 of a vector PDF figure to PNG using best available backend."""
    # 1. PyMuPDF (fitz)
    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open(pdf_path)
        pix = doc[0].get_pixmap(dpi=dpi, alpha=False)
        pix.save(str(png_path))
        doc.close()
        return True
    except Exception:
        pass

    # 2. pypdfium2
    try:
        import pypdfium2 as pdfium  # type: ignore

        doc = pdfium.PdfDocument(str(pdf_path))
        page = doc[0]
        bitmap = page.render(scale=dpi / 72.0)
        pil_img = bitmap.to_pil()
        pil_img.save(str(png_path))
        doc.close()
        return True
    except Exception:
        pass

    # 3. pdftoppm CLI (poppler-utils)
    if shutil.which("pdftoppm"):
        try:
            stem = png_path.with_suffix("")
            res = subprocess.run(
                ["pdftoppm", "-png", "-r", str(dpi), "-singlefile", str(pdf_path), str(stem)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if res.returncode == 0 and png_path.exists():
                return True
        except Exception:
            pass

    return False


def _inspect_pdf_metrics(pdf_path: Path) -> tuple[int, int, int]:
    """Return (pages, zh_chars, en_words) from compiled PDF with graceful fallbacks."""
    pages = 0
    txt = ""

    # 1. PyMuPDF
    try:
        import pymupdf  # type: ignore

        doc = pymupdf.open(pdf_path)
        pages = len(doc)
        txt = "".join(pg.get_text() for pg in doc)
        doc.close()
    except Exception:
        # 2. pypdf
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(str(pdf_path))
            pages = len(reader.pages)
            txt = "".join((pg.extract_text() or "") for pg in reader.pages)
        except Exception:
            # 3. pdfinfo / pdftotext CLI
            if shutil.which("pdfinfo"):
                try:
                    info = subprocess.run(["pdfinfo", str(pdf_path)], capture_output=True, text=True, timeout=15)
                    m = re.search(r"Pages:\s+(\d+)", info.stdout)
                    if m:
                        pages = int(m.group(1))
                except Exception:
                    pass
            if shutil.which("pdftotext"):
                try:
                    pt = subprocess.run(["pdftotext", str(pdf_path), "-"], capture_output=True, text=True, timeout=20)
                    if pt.returncode == 0:
                        txt = pt.stdout
                except Exception:
                    pass

    zh_chars = sum(1 for c in txt if "\u4e00" <= c <= "\u9fff")
    en_words = len(re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", txt))
    return pages, zh_chars, en_words


def select_tex_engine(template: dict[str, Any], override: str | None = None) -> str:
    """Pick the best available TeX engine for the template."""
    candidates: list[str] = []
    if override:
        candidates.append(override)
    for eng in template.get("preferred_engines") or ["xelatex", "lualatex", "pdflatex"]:
        if eng not in candidates:
            candidates.append(eng)
    for eng in ("xelatex", "lualatex", "pdflatex"):
        if eng not in candidates:
            candidates.append(eng)

    for eng in candidates:
        if shutil.which(eng):
            return eng
    raise RuntimeError(
        "No LaTeX engine found in PATH. Please install TeX Live (xelatex, lualatex, or pdflatex)."
    )


def sync_project_assets(project_dir: Path, template: dict[str, Any]) -> list[str]:
    """Sync style.sty and figures/ into project build/, and render PNG previews for web UI."""
    build_dir = project_dir / "build"
    rendered_dir = project_dir / "rendered_figs"
    figs_src_dir = project_dir / "figures"
    figs_dst_dir = build_dir / "figures"

    build_dir.mkdir(parents=True, exist_ok=True)
    rendered_dir.mkdir(parents=True, exist_ok=True)
    figs_dst_dir.mkdir(parents=True, exist_ok=True)

    # Copy style file: prefer project-local override, fallback to template directory
    style_name = template.get("style_file", "style.sty")
    local_style = project_dir / style_name
    tpl_style = Path(template["dir"]) / style_name
    if local_style.exists():
        shutil.copy2(local_style, build_dir / style_name)
    elif tpl_style.exists():
        shutil.copy2(tpl_style, build_dir / style_name)

    rendered: list[str] = []
    if not figs_src_dir.exists():
        return rendered

    for src in sorted(figs_src_dir.iterdir()):
        if not src.is_file():
            continue
        ext = src.suffix.lower()
        if ext not in {".pdf", ".png", ".jpg", ".jpeg", ".eps"}:
            continue
        dst = figs_dst_dir / src.name
        if not dst.exists() or src.stat().st_mtime > dst.stat().st_mtime:
            shutil.copy2(src, dst)

        if ext == ".pdf":
            png_path = rendered_dir / f"{src.stem}.png"
            if not png_path.exists() or src.stat().st_mtime > png_path.stat().st_mtime:
                if _render_pdf_to_png(dst, png_path):
                    rendered.append(png_path.name)
            else:
                rendered.append(png_path.name)
        elif ext in {".png", ".jpg", ".jpeg"}:
            preview_path = rendered_dir / src.name
            if not preview_path.exists() or src.stat().st_mtime > preview_path.stat().st_mtime:
                shutil.copy2(src, preview_path)
            rendered.append(preview_path.name)

    return rendered


def check_citation_order(blocks: list[dict[str, Any]]) -> dict[str, Any]:
    cited_order: list[str] = []
    seen: set[str] = set()
    bib_order: list[str] = []

    for b in blocks:
        if b.get("type") == "bibitem":
            ck = b.get("cite_key")
            if not ck:
                m = re.search(r"\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}", b.get("latex", ""))
                ck = m.group(1).strip() if m else ""
            if ck:
                bib_order.append(ck)
        else:
            ltx = re.sub(r"(?<!\\)%.*", "", b.get("latex", ""))
            for m in re.finditer(r"\\(?:cite|upcite|citep|citet)\{([^}]+)\}", ltx):
                for k in m.group(1).split(","):
                    k = k.strip()
                    if k and k not in seen:
                        seen.add(k)
                        cited_order.append(k)

    missing_in_bib = [k for k in cited_order if k not in bib_order]
    unused_in_bib = [k for k in bib_order if k not in cited_order]
    first_mismatch = None
    for idx, (ck, bk) in enumerate(zip(cited_order, bib_order), 1):
        if ck != bk:
            first_mismatch = {"index": idx, "cited": ck, "bib": bk}
            break
    ok = (cited_order == bib_order) and not missing_in_bib and not unused_in_bib
    return {
        "ok": ok,
        "cited_count": len(cited_order),
        "bib_count": len(bib_order),
        "missing_in_bib": missing_in_bib,
        "unused_in_bib": unused_in_bib,
        "first_mismatch": first_mismatch,
    }


def compile_project_to_pdf(
    project_dir: Path,
    engine_override: str | None = None,
) -> dict[str, Any]:
    """Full pipeline: paper.jsonl -> Template LaTeX -> 2-pass TeX -> main.pdf + diagnostics."""
    t0 = time.time()
    cfg = load_project_config(project_dir)
    template = get_template(cfg["template"])
    build_dir = project_dir / "build"
    last_build_json = build_dir / "last-build.json"
    jsonl_path = project_dir / "paper.jsonl"

    sync_project_assets(project_dir, template)
    blocks = load_jsonl(jsonl_path)
    cite_report = check_citation_order(blocks)

    errors: list[str] = []
    warnings: list[str] = []
    log_tail = ""
    ok = False
    pages = 0
    zh_chars_pdf = 0
    en_words_pdf = 0
    engine = ""

    try:
        engine = select_tex_engine(template, override=engine_override)
    except RuntimeError as exc:
        errors.append(str(exc))
        result = {
            "ok": False,
            "project_id": cfg["id"],
            "template": cfg["template"],
            "engine": "",
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "elapsed_sec": round(time.time() - t0, 2),
            "pages": 0,
            "zh_chars_pdf": 0,
            "en_words_pdf": 0,
            "blocks": len(blocks),
            "pdf_path": str(build_dir / "main.pdf"),
            "citation_check": cite_report,
            "errors": errors,
            "warnings": warnings,
            "log_tail": str(exc),
        }
        build_dir.mkdir(parents=True, exist_ok=True)
        last_build_json.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return result

    reconstruct_project_latex(blocks, template, build_dir, engine=engine)

    run_dir = Path(tempfile.mkdtemp(prefix=".run.", dir=str(build_dir)))
    try:
        cmd = [
            engine,
            "-interaction=nonstopmode",
            "-halt-on-error",
            f"-output-directory={run_dir}",
            "main.tex",
        ]
        for pass_idx in (1, 2):
            proc = subprocess.run(
                cmd,
                cwd=str(build_dir),
                env=os.environ.copy(),
                capture_output=True,
                text=True,
                timeout=120,
            )
            if proc.returncode != 0:
                errors.append(f"{engine} pass {pass_idx} exited with code {proc.returncode}")
                log_tail = (proc.stdout + "\n" + proc.stderr)[-4000:]
                break

        log_file = run_dir / "main.log"
        if log_file.exists():
            log_text = log_file.read_text(encoding="utf-8", errors="replace")
            (build_dir / "last-run.log").write_text(log_text, encoding="utf-8")
            for ln in log_text.splitlines():
                if any(
                    tok in ln
                    for tok in (
                        "Missing character:",
                        "Undefined control sequence",
                        "There were undefined references",
                        "Citation `",
                        "LaTeX Error:",
                        "! ",
                    )
                ):
                    errors.append(ln.strip())
                elif any(
                    tok in ln
                    for tok in (
                        "Overfull \\hbox",
                        "Underfull \\hbox",
                        "Package xeCJK Warning",
                    )
                ):
                    warnings.append(ln.strip())
            if not log_tail:
                log_tail = log_text[-3500:]

        pdf_src = run_dir / "main.pdf"
        pdf_dst = build_dir / "main.pdf"
        if not errors and pdf_src.exists():
            shutil.copy2(pdf_src, pdf_dst)
            pages, zh_chars_pdf, en_words_pdf = _inspect_pdf_metrics(pdf_dst)
            ok = True
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)

    result = {
        "ok": ok,
        "project_id": cfg["id"],
        "template": cfg["template"],
        "engine": engine,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "elapsed_sec": round(time.time() - t0, 2),
        "pages": pages,
        "zh_chars_pdf": zh_chars_pdf,
        "en_words_pdf": en_words_pdf,
        "blocks": len(blocks),
        "pdf_path": str(build_dir / "main.pdf"),
        "citation_check": cite_report,
        "errors": errors[:30],
        "warnings": warnings[:30],
        "log_tail": log_tail,
    }
    last_build_json.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile a Paper Studio project JSONL to PDF.")
    parser.add_argument("--project", default=None, help="Project ID under projects/")
    parser.add_argument("--engine", default=None, help="Force TeX engine (xelatex/lualatex/pdflatex)")
    args = parser.parse_args()

    pdir = resolve_project_dir(args.project)
    res = compile_project_to_pdf(pdir, engine_override=args.engine)
    print(json.dumps({k: v for k, v in res.items() if k != "log_tail"}, ensure_ascii=False, indent=2))
    if not res["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
