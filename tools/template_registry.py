#!/usr/bin/env python3
"""Template registry and LaTeX document reconstruction engine for Paper Studio."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any


STUDIO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = STUDIO_ROOT / "templates"


def list_templates() -> list[dict[str, Any]]:
    """Return metadata for all installed paper templates."""
    out: list[dict[str, Any]] = []
    if not TEMPLATES_DIR.exists():
        return out
    for tdir in sorted(TEMPLATES_DIR.iterdir()):
        meta_file = tdir / "template.json"
        if not tdir.is_dir() or not meta_file.exists():
            continue
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
            data["dir"] = str(tdir)
            out.append(data)
        except Exception:
            continue
    return out


def get_template(template_id: str) -> dict[str, Any]:
    tdir = TEMPLATES_DIR / template_id
    meta_file = tdir / "template.json"
    if not meta_file.exists():
        available = [t["id"] for t in list_templates()]
        raise KeyError(f"Unknown template '{template_id}'. Available: {', '.join(available)}")
    data = json.loads(meta_file.read_text(encoding="utf-8"))
    data["dir"] = str(tdir)
    return data


def _has_tex_class(cls_name: str) -> bool:
    if not shutil.which("kpsewhich"):
        return False
    try:
        res = subprocess.run(
            ["kpsewhich", f"{cls_name}.cls"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return res.returncode == 0 and bool(res.stdout.strip())
    except Exception:
        return False


def _join_sentences(items: list[dict[str, Any]], sep_default: str = "") -> str:
    """Join sentence blocks belonging to the same paragraph/abstract/item cleanly."""
    parts: list[str] = []
    for i, b in enumerate(items):
        ltx = (b.get("latex") or "").strip()
        if not ltx:
            continue
        if i > 0:
            sep = b.get("join_before")
            if sep is None:
                sep = sep_default
            parts.append(sep)
        parts.append(ltx)
    return "".join(parts)


def reconstruct_project_latex(
    blocks: list[dict[str, Any]],
    template: dict[str, Any],
    out_dir: Path,
    engine: str = "lualatex",
) -> dict[str, Path]:
    """Reconstruct complete LaTeX sources losslessly from paper.jsonl using a template."""
    out_dir.mkdir(parents=True, exist_ok=True)
    mode = template.get("frontmatter_mode", "bilingual_cn_en")
    lang = template.get("language", "zh")
    sep_default = " " if lang == "en" else ""

    fm_types = {
        "title_cn", "abstract_cn", "keywords_cn",
        "title_en", "abstract_en", "keywords_en",
        "title", "authors", "abstract", "keywords", "ccs_concepts",
    }
    fm_groups: dict[str, list[dict[str, Any]]] = {k: [] for k in fm_types}
    bib_chunks: list[str] = []
    extra_groups: dict[str, dict[str, list[dict[str, Any]]]] = {
        "innovation": {},
        "acknowledgment": {},
    }
    extra_order: dict[str, list[str]] = {
        "innovation": [],
        "acknowledgment": [],
    }
    body_blocks: list[dict[str, Any]] = []

    for b in blocks:
        btype = b.get("type", "")
        if btype in fm_groups:
            fm_groups[btype].append(b)
        elif btype == "bibitem":
            ltx = (b.get("latex") or "").strip()
            if ltx:
                bib_chunks.append(ltx)
        elif btype in extra_groups:
            pid = b.get("para_id") or b.get("id")
            if pid not in extra_groups[btype]:
                extra_groups[btype][pid] = []
                extra_order[btype].append(pid)
            extra_groups[btype][pid].append(b)
        else:
            body_blocks.append(b)

    # 1. Reconstruct frontmatter.tex according to template frontmatter_mode
    fm_lines: list[str] = []
    if mode == "bilingual_cn_en":
        cn_title = _join_sentences(fm_groups["title_cn"])
        authors = _join_sentences(fm_groups["authors"])
        cn_abs_body = _join_sentences(fm_groups["abstract_cn"])
        cn_abs = cn_abs_body if (not cn_abs_body or cn_abs_body.startswith("\\field{")) else f"\\field{{摘\\quad 要：}}{{{cn_abs_body}}}"
        cn_kw_body = _join_sentences(fm_groups["keywords_cn"])
        cn_kw = cn_kw_body if (not cn_kw_body or cn_kw_body.startswith("\\field{")) else f"\\field{{关键词：}}{{{cn_kw_body}}}"
        en_title = _join_sentences(fm_groups["title_en"])
        en_abs_body = _join_sentences(fm_groups["abstract_en"], sep_default=" ")
        en_abs = en_abs_body if (not en_abs_body or en_abs_body.startswith("\\field{")) else f"\\field{{Abstract:}}{{{en_abs_body}}}"
        en_kw_body = _join_sentences(fm_groups["keywords_en"])
        en_kw = en_kw_body if (not en_kw_body or en_kw_body.startswith("\\field{")) else f"\\field{{Key words:}}{{{en_kw_body}}}"

        if cn_title:
            fm_lines.append(cn_title)
        if authors:
            fm_lines.append(authors)
        if cn_abs or cn_kw:
            fm_lines.append("{\\zihao{-5}")
            if cn_abs:
                fm_lines.append(cn_abs)
            if cn_kw:
                fm_lines.append(cn_kw)
            fm_lines.append("}")
        if en_title:
            fm_lines.append(en_title)
        if en_abs or en_kw:
            fm_lines.append("{\\zihao{-5}")
            if en_abs:
                fm_lines.append(en_abs)
            if en_kw:
                fm_lines.append(en_kw)
            fm_lines.append("}")
    else:
        # English conference / preprint modes (ieee, acm, neurips)
        title = _join_sentences(fm_groups["title"] or fm_groups["title_en"], sep_default=" ")
        authors = _join_sentences(fm_groups["authors"], sep_default=" ")
        abs_body = _join_sentences(fm_groups["abstract"] or fm_groups["abstract_en"], sep_default=" ")
        kw_body = _join_sentences(fm_groups["keywords"] or fm_groups["keywords_en"], sep_default=" ")
        ccs_body = _join_sentences(fm_groups["ccs_concepts"], sep_default=" ")

        if title:
            fm_lines.append(title)
        if authors:
            fm_lines.append(authors)
        if mode in {"english_ieee", "english_acm"}:
            fm_lines.append("\\PaperMaketitle")
        elif mode == "english_neurips":
            fm_lines.append("\\PaperMaketitle")
        if abs_body:
            if abs_body.startswith("\\begin{"):
                fm_lines.append(abs_body)
            else:
                fm_lines.append("\\begin{PaperAbstract}\n" + abs_body + "\n\\end{PaperAbstract}")
        if ccs_body:
            fm_lines.append(f"\\PaperCCS{{{ccs_body}}}")
        if kw_body:
            fm_lines.append(f"\\PaperKeywords{{{kw_body}}}")

    (out_dir / "frontmatter.tex").write_text("\n".join(fm_lines) + "\n", encoding="utf-8")

    # 2. Reconstruct body.tex preserving paragraphs, lists, equations, figures, tables
    body_chunks: list[str] = []
    i = 0
    n = len(body_blocks)
    structural_types = {"section", "subsection", "subsubsection", "figure", "table", "equation"}
    while i < n:
        b = body_blocks[i]
        btype = b.get("type", "")
        if btype in structural_types:
            ltx = (b.get("latex") or "").strip()
            if ltx:
                body_chunks.append(ltx)
            i += 1
            continue

        pid = b.get("para_id") or b.get("id")
        group = [b]
        i += 1
        while i < n:
            nb = body_blocks[i]
            if nb.get("type") in structural_types:
                break
            if (nb.get("para_id") or nb.get("id")) != pid:
                break
            group.append(nb)
            i += 1

        has_list = any(x.get("list_env") for x in group)
        if not has_list:
            para_tex = _join_sentences(group, sep_default=sep_default)
            if para_tex:
                body_chunks.append(para_tex)
        else:
            lead_sents = [x for x in group if x.get("list_role") == "lead"]
            item_sents = [x for x in group if x.get("list_role") == "item"]
            tail_sents = [x for x in group if x.get("list_role") == "tail"]
            env_name = next((x.get("list_env") for x in group if x.get("list_env")), "itemize")

            lines_out: list[str] = []
            if lead_sents:
                lines_out.append(_join_sentences(lead_sents, sep_default=sep_default))
            if item_sents:
                lines_out.append(f"\\begin{{{env_name}}}")
                by_item: dict[int, list[dict[str, Any]]] = {}
                item_keys: list[int] = []
                for x in item_sents:
                    k = int(x.get("item_idx", 1))
                    if k not in by_item:
                        by_item[k] = []
                        item_keys.append(k)
                    by_item[k].append(x)
                for k in item_keys:
                    lines_out.append("\\item " + _join_sentences(by_item[k], sep_default=sep_default))
                lines_out.append(f"\\end{{{env_name}}}")
            if tail_sents:
                lines_out.append(_join_sentences(tail_sents, sep_default=sep_default))
            body_chunks.append("\n".join(lines_out))

    (out_dir / "body.tex").write_text("\n\n".join(body_chunks) + "\n", encoding="utf-8")

    # 3. Reconstruct references.tex
    refs_title = template.get("references_title", "参考文献" if lang == "zh" else "References")
    refs_size = "\\zihao{5}" if lang == "zh" else "\\footnotesize"
    refs_lines = [
        f"\\section*{{{refs_title}}}",
        f"{{{refs_size}\\renewcommand{{\\section}}[2]{{}}",
        "\\begin{thebibliography}{99}",
        "\\setlength{\\itemsep}{2pt}\\setlength{\\parskip}{0pt}",
        "",
        "\n\n".join(bib_chunks),
        "\\end{thebibliography}}",
        "",
    ]
    (out_dir / "references.tex").write_text("\n".join(refs_lines), encoding="utf-8")

    # 4. Reconstruct optional extra sections (innovation / acknowledgment)
    extra_files: list[str] = []
    extra_titles = {
        "innovation": template.get("innovation_title", "创新说明"),
        "acknowledgment": template.get("acknowledgment_title", "致谢" if lang == "zh" else "Acknowledgments"),
    }
    for key in ("acknowledgment", "innovation"):
        if extra_order[key]:
            paras = [_join_sentences(extra_groups[key][pid], sep_default=sep_default) for pid in extra_order[key] if extra_groups[key][pid]]
            if paras:
                fname = f"{key}.tex"
                content = f"\\section*{{{extra_titles[key]}}}\n" + "\n\n".join(paras) + "\n"
                (out_dir / fname).write_text(content, encoding="utf-8")
                extra_files.append(key)

    # 5. Reconstruct main.tex with automatic ctexart -> article fallback for CJK templates
    doc_class = template.get("documentclass", "article")
    doc_opts = template.get("document_options", "10pt,a4paper")
    if doc_class == "ctexart" and not _has_tex_class("ctexart"):
        doc_class = "article"
        doc_opts = "10.5pt,a4paper"

    style_pkg = Path(template.get("style_file", "style.sty")).stem
    sec_start = int(template.get("section_start", 1))
    two_col_body = bool(template.get("twocolumn_body", False))

    main_lines = [
        f"% !TeX program = {engine}",
        "% Auto-generated by Paper Studio from paper.jsonl — do not edit manually",
        f"\\documentclass[{doc_opts}]{{{doc_class}}}",
        f"\\usepackage{{{style_pkg}}}",
        "\\begin{document}",
    ]
    if two_col_body:
        main_lines.append("\\twocolumn[")
        main_lines.append("  \\input{frontmatter}")
        main_lines.append("  \\vspace{0.8em}")
        main_lines.append("]")
    else:
        main_lines.append("\\input{frontmatter}")

    if sec_start != 1:
        main_lines.append(f"\\setcounter{{section}}{{{sec_start - 1}}}")
    main_lines.append("\\input{body}")
    if "acknowledgment" in extra_files and lang == "en":
        main_lines.append("\\input{acknowledgment}")
    if bib_chunks:
        main_lines.append("\\input{references}")
    if "acknowledgment" in extra_files and lang != "en":
        main_lines.append("\\input{acknowledgment}")
    if "innovation" in extra_files:
        main_lines.append("\\input{innovation}")
    main_lines.append("\\end{document}")

    (out_dir / "main.tex").write_text("\n".join(main_lines) + "\n", encoding="utf-8")

    return {
        "main": out_dir / "main.tex",
        "frontmatter": out_dir / "frontmatter.tex",
        "body": out_dir / "body.tex",
        "references": out_dir / "references.tex",
    }
