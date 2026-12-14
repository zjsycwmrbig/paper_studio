# 中文核心期刊模板（双语摘要·电子学报体例）

- **模板 ID**: `cn_journal_dzxb`
- **适用期刊**: 《电子学报》《计算机学报》《软件学报》《通信学报》等国内一级学术期刊
- **主要特性**:
  - 节编号默认从 `0 引言` 开始（可在 `template.json` 中修改 `section_start` 为 `1`）
  - 内置中英文双语标题、摘要与关键词区块
  - 支持文末独立「创新说明」节与 GB/T 7714 顺序编码参考文献
  - 自动兼容完整 TeX Live（`ctexart` + `xelatex`）与精简 Linux 容器（`article` + `lualatex` + Noto CJK）
