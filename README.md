# Paper Studio · 泛化结构化论文编写与版本工作台

**Paper Studio** 是一套以 **`paper.jsonl` 作为唯一事实来源（Single Source of Truth）** 的通用学术论文写作、精读审稿、AI 协同改稿、版本回溯与多模板 LaTeX/PDF 编译系统。

核心服务**零第三方 Python 依赖**（仅需 Python 3.9+ 标准库与本地 TeX Live），内置 **5 套开箱即用的中英文学术论文模板**，支持多项目隔离管理，解压即可直接上手。

## 快速上手（3 步启动）

```bash
cd paper-studio

# 1. 查看内置论文模板
./studio templates

# 2. 基于任意模板创建你的论文项目（也可在网页端点击“+ 新建”直接创建）
./studio init my_paper -t ieee_conference --title "My Research Paper Title"

# 3. 编译 PDF 并前台启动本地网页工作台（默认 http://127.0.0.1:8765）
./studio compile --project my_paper
./studio start --project my_paper
```

> 仓库已预置示例项目 `projects/demo_cn_journal`，解压后直接运行 `./studio start` 即可在浏览器体验全部功能。

## 内置论文模板一览

| 模板 ID | 模板名称 | 语言 | 排版体例 | 适用期刊 / 会议 |
|---|---|---|---|---|
| `cn_journal_dzxb` | 中文核心期刊（双语摘要·电子学报体例） | 中文 | 单栏 · `0 引言` · 双语摘要 · 创新说明 | 《电子学报》《计算机学报》《软件学报》《通信学报》 |
| `ieee_conference` | IEEE 国际会议双栏模板 | English | 双栏 · 罗马节号 · `Index Terms` | IEEE INFOCOM / GLOBECOM / ICC / ICDCS / S&P |
| `acm_sigconf` | ACM 计算机顶会双栏模板 | English | 双栏 · 无衬线节标题 · `CCS Concepts` | ACM SIGCOMM / CCS / MobiCom / CoNEXT / CHI |
| `neurips_preprint` | NeurIPS / arXiv 机器学习单栏预印本 | English | 单栏 · 上下横线标题栏 · 居中摘要 | NeurIPS / ICML / ICLR / arXiv Preprint |
| `cn_thesis_chapter` | 中文硕博学位论文模板（GB/T 规范） | 中文 | 单栏 · 1.5 倍行距 · 双语摘要 · 致谢 | 硕博学位论文 / 开题报告 / 长篇技术报告 |

所有模板均内置自包含 `style.sty`，支持在完整 TeX Live（`xelatex` + `ctexart`）与精简 Linux 容器（`lualatex` + Noto CJK / `pdflatex`）下自动探测引擎并零报错编译。

## 核心能力

- **逐句结构化写作（`paper.jsonl`）**：每行一个自包含 JSON 块（唯一 ID、句意大纲 `gist`、段落归属 `para_id`、引文键 `citations`、纯文本 `plain_text` 与无损 `latex` 源码），兼顾人类精读与 AI 精准定位修改。
- **多项目 & 多模板工作台**：顶栏一键切换不同论文项目或从模板新建项目；每个项目独立保存 `paper.jsonl`、点评、审核状态、插图、编译产物与版本快照。
- **精读审核与 AI 协同改稿**：支持 6 态审核标记（未审核 / 已审核 / 新改动 / 延后 / 待补实验 / 待重点改）、单块点评与多块联合点评，一键导出结构化修改提示词（自动高亮已审核块防误改）。
- **一键编译与质量诊断**：`paper.jsonl -> LaTeX -> 双遍编译 -> main.pdf`，自动检查编译报错、缺字、Overfull 警告以及**正文引用与参考文献列表顺序一致性**。
- **不可变版本快照与安全回溯**：每次网页端编辑或回溯前自动创建备份快照，支持块级 Unified Diff 对比与一键回滚。
- **存量 LaTeX 稿件导入**：提供 `./studio import <source.tex> --project <id> --lang zh|en`，可将已有 `.tex` 稿件无损切分为逐句 `paper.jsonl`。

## 常用命令行参考

```bash
./studio templates                                  # 列出所有内置模板
./studio list                                       # 列出所有论文项目
./studio init <项目ID> -t <模板ID> [--title "标题"]  # 从模板新建项目
./studio start [PORT] [--project <项目ID>]           # 前台启动 Web 工作台（Ctrl+C 停止）
./studio stop                                       # 在另一终端优雅停止服务
./studio status                                     # 查看服务运行状态
./studio compile [--project <项目ID>]               # 编译项目为 PDF 并输出校验报告
./studio import <file.tex> --project <项目ID> [--lang zh|en]  # 导入已有 .tex 稿件
./studio snapshot "完成引言定稿" --project <项目ID>  # 创建版本快照
```

## 目录结构

```text
paper-studio/
├── studio                   # 统一 CLI 入口
├── server.py                # 零外部依赖多项目本地 Web 服务
├── web/index.html           # 逐句精读、点评、PDF 预览与版本回溯前端
├── tools/
│   ├── project_manager.py   # 多项目发现、配置与初始化
│   ├── template_registry.py # 模板注册表与 LaTeX 还原引擎
│   ├── compiler.py          # 多引擎编译器与引文/缺字校验器
│   ├── version_store.py     # 不可变版本快照、Diff 与回溯引擎
│   └── import_latex.py      # 已有 LaTeX 稿件 -> paper.jsonl 导入器
├── templates/               # 5 套内置论文模板（可直接复制扩展）
├── projects/                # 用户论文项目工作区（预置 demo_cn_journal）
└── docs/                    # 上手工作流、JSONL 规范与自定义模板开发指南
```

## 延伸文档

- [快速上手与协作工作流](docs/快速上手与协作工作流.md)
- [JSONL 数据结构规范](docs/JSONL数据结构规范.md)
- [自定义论文模板开发指南](docs/自定义论文模板开发指南.md)
