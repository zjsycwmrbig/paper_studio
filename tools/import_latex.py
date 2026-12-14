#!/usr/bin/env python3
"""Generalized LaTeX -> sentence-level paper.jsonl importer.

Supports importing an existing Chinese or English LaTeX manuscript (.tex)
into a Paper Studio project with lossless LaTeX preservation.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any

from project_manager import resolve_project_dir
from version_store import create_snapshot, save_jsonl


def split_cn_sentences(ltx: str) -> list[str]:
    """Split Chinese LaTeX paragraph into sentences without breaking {...} or $...$."""
    s = ltx.strip()
    if not s:
        return []
    sents: list[str] = []
    buf: list[str] = []
    brace_depth = 0
    in_math = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(s[i + 1])
            i += 2
            continue
        if ch == "$":
            in_math = not in_math
            buf.append(ch)
            i += 1
            continue
        if ch == "{":
            brace_depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == "}":
            brace_depth = max(0, brace_depth - 1)
            buf.append(ch)
            i += 1
            continue
        buf.append(ch)
        if brace_depth == 0 and not in_math:
            if ch == "。":
                while i + 1 < n and s[i + 1] in ("”", "」", "）"):
                    i += 1
                    buf.append(s[i])
                part = "".join(buf).strip()
                if part:
                    sents.append(part)
                buf = []
            elif ch == "；":
                rest = s[i + 1:].lstrip()
                if re.match(r"^(?:（[2-9]）|\([2-9]\))", rest) or len("".join(buf)) >= 75:
                    part = "".join(buf).strip()
                    if part:
                        sents.append(part)
                    buf = []
        i += 1
    tail = "".join(buf).strip()
    if tail:
        sents.append(tail)
    return sents


def split_en_sentences(ltx: str) -> list[str]:
    """Split English LaTeX paragraph into sentences without breaking {...}, $...$, or abbreviations."""
    s = re.sub(r"\s+", " ", ltx.strip())
    if not s:
        return []
    abbrevs = ("Fig.", "Tab.", "Eq.", "Sec.", "Ref.", "e.g.", "i.e.", "et al.", "vs.", "Dr.", "Prof.")
    sents: list[str] = []
    buf: list[str] = []
    brace_depth = 0
    in_math = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(s[i + 1])
            i += 2
            continue
        if ch == "$":
            in_math = not in_math
            buf.append(ch)
            i += 1
            continue
        if ch == "{":
            brace_depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == "}":
            brace_depth = max(0, brace_depth - 1)
            buf.append(ch)
            i += 1
            continue
        buf.append(ch)
        if brace_depth == 0 and not in_math and ch in (".", "!", "?"):
            cur = "".join(buf)
            if not any(cur.endswith(ab) for ab in abbrevs):
                if i + 2 < n and s[i + 1] == " " and (s[i + 2].isupper() or s[i + 2] == "\\"):
                    part = cur.strip()
                    if part:
                        sents.append(part)
                    buf = []
                    i += 2
                    continue
        i += 1
    tail = "".join(buf).strip()
    if tail:
        sents.append(tail)
    return sents


def extract_citations(ltx: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for m in re.finditer(r"\\(?:cite|upcite|citep|citet)\{([^}]+)\}", ltx):
        for k in m.group(1).split(","):
            k = k.strip()
            if k and k not in seen:
                seen.add(k)
                out.append(k)
    return out


def latex_to_plain(ltx: str) -> str:
    s = re.sub(r"(?<!\\)%.*", "", ltx)
    s = re.sub(r"\\label\{[^}]+\}", "", s)
    s = re.sub(r"\\(?:section|subsection|subsubsection)\*?\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:textbf|textit|emph|texttt|text|mathrm)\{([^}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:cite|upcite|citep|citet)\{([^}]+)\}", r"[\1]", s)
    s = re.sub(r"\\eqref\{([^}]+)\}", r"(\1)", s)
    s = re.sub(r"\\ref\{([^}]+)\}", r"\1", s)
    s = s.replace("~", " ").replace("\\%", "%").replace("\\_", "_")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def make_gist(plain: str, lang: str) -> str:
    txt = plain.strip()
    if lang == "zh":
        return txt[:24] + ("…" if len(txt) > 24 else "")
    words = txt.split()
    return " ".join(words[:9]) + ("…" if len(words) > 9 else "")


def import_tex_file(tex_path: Path, lang: str = "zh") -> list[dict[str, Any]]:
    raw = tex_path.read_text(encoding="utf-8")
    # Strip comments line-by-line (preserve \%)
    lines = [re.sub(r"(?<!\\)%.*", "", ln) for ln in raw.splitlines()]
    text = "\n".join(lines)

    # Extract body between \begin{document} and \end{document} if present
    m_doc = re.search(r"\\begin\{document\}(.*?)\\end\{document\}", text, flags=re.S)
    body = m_doc.group(1).strip() if m_doc else text.strip()

    # Extract bibitems if present
    bib_blocks: list[dict[str, Any]] = []
    m_bib = re.search(r"\\begin\{thebibliography\}\{[^}]*\}(.*?)\\end\{thebibliography\}", body, flags=re.S)
    if m_bib:
        bib_body = m_bib.group(1)
        body = body[: m_bib.start()] + body[m_bib.end() :]
        parts = re.split(r"(?=\\bibitem)", bib_body)
        idx = 1
        for p in parts:
            p = p.strip()
            if not p.startswith("\\bibitem"):
                continue
            km = re.match(r"\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}", p)
            ck = km.group(1).strip() if km else f"ref{idx}"
            plain = latex_to_plain(re.sub(r"^\\bibitem(?:\[[^\]]*\])?\{[^}]+\}\s*", "", p))
            bib_blocks.append({
                "id": f"REF-{idx:02d}",
                "order": 0,
                "type": "bibitem",
                "para_id": f"REF-{idx:02d}",
                "section_path": ["参考文献" if lang == "zh" else "References"],
                "cite_key": ck,
                "gist": f"[{idx}] {ck}",
                "citations": [],
                "plain_text": plain,
                "latex": p,
                "meta": {"zh_chars": len(re.findall(r"[\u4e00-\u9fff]", plain)), "source": tex_path.name},
            })
            idx += 1

    # Tokenize into environments (figure/table/equation/align) vs headings vs paragraphs
    env_pat = re.compile(
        r"(\\begin\{(figure\*?|table\*?|equation\*?|align\*?)\}.*?\\end\{\2\})",
        flags=re.S,
    )
    chunks = env_pat.split(body)
    blocks: list[dict[str, Any]] = []
    sec_num = 0
    sub_num = 0
    para_num = 0
    fig_num = 0
    tab_num = 0
    eq_num = 0
    cur_path = ["正文" if lang == "zh" else "Body"]

    split_fn = split_cn_sentences if lang == "zh" else split_en_sentences
    join_sep = "" if lang == "zh" else " "

    i = 0
    while i < len(chunks):
        chunk = chunks[i].strip()
        if not chunk:
            i += 1
            continue
        if i + 1 < len(chunks) and chunk.startswith("\\begin{"):
            env_name = chunks[i + 1].rstrip("*")
            i += 2
            btype = "equation" if env_name in ("equation", "align") else env_name
            if btype == "figure":
                fig_num += 1
                bid = f"FIG-{fig_num:02d}"
            elif btype == "table":
                tab_num += 1
                bid = f"TAB-{tab_num:02d}"
            else:
                eq_num += 1
                bid = f"EQ-{eq_num:02d}"
            cap_m = re.search(r"\\caption\{([^}]*)\}", chunk)
            plain = latex_to_plain(cap_m.group(1) if cap_m else chunk)
            blocks.append({
                "id": bid,
                "order": 0,
                "type": btype,
                "para_id": bid,
                "section_path": list(cur_path),
                "gist": make_gist(plain or bid, lang),
                "citations": extract_citations(chunk),
                "plain_text": plain or bid,
                "latex": chunk,
                "meta": {"zh_chars": len(re.findall(r"[\u4e00-\u9fff]", plain)), "source": tex_path.name},
            })
            continue

        # Normal text chunk: split by blank lines
        for para in re.split(r"\n\s*\n+", chunk):
            para = para.strip()
            if not para:
                continue
            hm = re.match(r"^\\(section|subsection|subsubsection)\*?\{([^}]*)\}", para)
            if hm:
                htype, htitle = hm.group(1), hm.group(2).strip()
                if htype == "section":
                    sec_num += 1
                    sub_num = 0
                    para_num = 0
                    cur_path = [f"{sec_num} {htitle}"]
                    bid = f"S{sec_num}-H"
                elif htype == "subsection":
                    sub_num += 1
                    cur_path = [cur_path[0], f"{sec_num}.{sub_num} {htitle}"]
                    bid = f"S{sec_num}-{sub_num}-H"
                else:
                    bid = f"S{sec_num}-{sub_num}-SS-{len(blocks)+1}"
                blocks.append({
                    "id": bid,
                    "order": 0,
                    "type": htype,
                    "para_id": bid,
                    "section_path": list(cur_path),
                    "gist": htitle,
                    "citations": [],
                    "plain_text": htitle,
                    "latex": para,
                    "meta": {"zh_chars": len(re.findall(r"[\u4e00-\u9fff]", htitle)), "source": tex_path.name},
                })
                continue

            para_num += 1
            pid = f"S{sec_num}-P{para_num}"
            sents = split_fn(para)
            for s_idx, sent in enumerate(sents, 1):
                plain = latex_to_plain(sent)
                blocks.append({
                    "id": f"{pid}-S{s_idx:02d}",
                    "order": 0,
                    "type": "sentence",
                    "para_id": pid,
                    "section_path": list(cur_path),
                    "gist": make_gist(plain, lang),
                    "citations": extract_citations(sent),
                    "plain_text": plain,
                    "latex": sent,
                    "meta": {"zh_chars": len(re.findall(r"[\u4e00-\u9fff]", plain)), "source": tex_path.name},
                    "join_before": None if s_idx == 1 else join_sep,
                })
        i += 1

    blocks.extend(bib_blocks)
    return blocks


def main() -> None:
    parser = argparse.ArgumentParser(description="Import an existing LaTeX file into a Paper Studio project.")
    parser.add_argument("tex_file", help="Path to source .tex file")
    parser.add_argument("--project", required=True, help="Target project ID under projects/")
    parser.add_argument("--lang", choices=("zh", "en"), default="zh", help="Sentence splitting language")
    args = parser.parse_args()

    tex_path = Path(args.tex_file).resolve()
    if not tex_path.exists():
        raise SystemExit(f"Source file not found: {tex_path}")
    pdir = resolve_project_dir(args.project)
    blocks = import_tex_file(tex_path, lang=args.lang)
    save_jsonl(blocks, pdir / "paper.jsonl")
    snap = create_snapshot(pdir, message=f"imported from {tex_path.name}", author="importer")
    print(f"Imported {len(blocks)} blocks into {pdir / 'paper.jsonl'} (snapshot {snap['version_id']})")


if __name__ == "__main__":
    main()
