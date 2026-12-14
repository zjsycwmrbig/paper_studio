# `paper.jsonl` 数据结构规范

Paper Studio 中每篇论文的唯一事实来源是项目目录下的 `paper.jsonl`（每行一个合法 JSON 对象，按 `order` 递增排列）。

## 核心字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `id` | string | 是 | 全局唯一块标识（如 `FM-TITLE-CN`、`S1-P2-S03`、`TAB-01`、`REF-01`） |
| `order` | int | 是 | 块顺序编号（保存时自动重排为 `1..N`） |
| `type` | string | 是 | 块类型（见下表） |
| `para_id` | string | 是 | 段落分组 ID；连续相同 `para_id` 的 `sentence` 块会合并还原为同一自然段 |
| `section_path` | string[] | 是 | 章节路径（用于左侧大纲树与面包屑显示），如 `["1 系统模型", "1.1 问题定义"]` |
| `gist` | string | 是 | 精炼句意大纲（建议中文 10–24 字 / 英文 6–12 词） |
| `citations` | string[] | 是 | 本块引用的文献键列表（与 `bibitem` 的 `cite_key` 对应） |
| `plain_text` | string | 是 | 去除 LaTeX 控制符后的纯文本（供网页精读、全文检索与字数统计） |
| `latex` | string | 是 | 无损 LaTeX 源码（编译还原的唯一依据） |
| `join_before` | string \| null | 否 | 与同段前一句拼接时的分隔符（段首为 `null`，中文句间为 `""`，英文句间为 `" "`） |
| `list_env` | string | 否 | 列表环境名（`enumerate` / `itemize`） |
| `list_role` | string | 否 | 列表角色：`lead`（导语）、`item`（列表项）、`tail`（收尾句） |
| `item_idx` | int | 否 | 当 `list_role="item"` 时所属条目的序号（同号多句合并为同一个 `\item`） |
| `cite_key` | string | 否 | 仅 `type="bibitem"` 使用，对应 `\bibitem{<cite_key>}` |
| `meta` | object | 否 | 扩展元信息（如 `zh_chars`、`source`） |

## 支持的块类型（`type`）

- **前置信息**：`title_cn`、`abstract_cn`、`keywords_cn`、`title_en`、`abstract_en`、`keywords_en`（中文双语模板）；`title`、`authors`、`abstract`、`keywords`、`ccs_concepts`（英文会议/预印本模板）
- **结构标题**：`section`、`subsection`、`subsubsection`
- **正文与元素**：`sentence`、`equation`、`figure`、`table`
- **文末区块**：`bibitem`（参考文献条目）、`acknowledgment`（致谢）、`innovation`（创新说明）
