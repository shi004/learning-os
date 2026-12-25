# Obsidian 知识视图与防覆盖规范（`~/LearningOS/vault`）

`~/LearningOS/vault` 是独立的单 Vault 学习知识库（**切勿写入 `D:\Obsidian` 软件安装目录**），支持不同学科/学习项目按子目录清晰隔离。

---

## 一、Vault 统一 `00~06` 目录结构

```text
~/LearningOS/vault/
├── 00_Dashboard.md                     # 今日到期穿插队列、薄弱前置告警、JOL 过度自信 + 学科全景 Mermaid 与原生图谱筛选提示
├── 01_Misconceptions.md                # 跨科目高频误解总账（全科目通用思维盲区）
└── Projects\
    └── <subject_folder>\               # 每个学习项目独立子目录（如 操作系统 / Rust / 中储粮信息技术岗面试冲刺）
        ├── 00_知识地图 - <科目名>.md   # 考纲权重表 + 传递归约极简 Mermaid 先修主干 + ## 关联科目（带科目名直接驱动 Obsidian 原生关系图谱；自动无损迁移旧 00_知识地图.md）
        ├── 00_知识地图.canvas          # 本科 Obsidian 原生知识白板（顶部「课程讲义」Group 含同科目派生连线 + 宽间距防交叉先修主干；不另建根目录总览 .canvas）
        ├── 01_资料索引\                # 本地资料库与学习路线
        │   ├── 00_路线与必读清单.md    # 无资料冷启动或用户手写的宏观路线与必读清单（永不被系统覆盖）
        │   ├── 00_资料库目录.md        # save_source_material 自动维护的已归档资料索引（marker 保护）
        │   └── sources\                # 归档原始 PDF / Markdown / TXT 资料原件（供 SQLite FTS5 按页溯源）
        ├── 02_课程讲义\                # 专题微课讲义（主线小节 + 默认折叠追问深挖 Callout + 关联概念卡双链）
        ├── 03_概念卡\                  # 纯净原子概念卡（含 [[关联讲义]]、[[前置依赖]] 双链、FSRS 状态）
        ├── 04_错题本\                  # 左错右正双栏错题卡 + 错因标签 + 变式记录
        ├── 05_训练日志\                # 每日训练与费曼复述记录（按需生成或手写）
        └── 06_附件\                    # 离线附件库（长期保留）
            ├── images\                 # 讲义配图/截图（![[...]] 嵌入）
            └── demos\                  # 离线单文件 Generative UI 交互演示 HTML（系统浏览器可离线打开）
```

> **旧版目录无损自动迁移**：执行 `sync_obsidian_vault` 时，内核会自动把旧版 `10_资料索引 → 01_资料索引`、`20_概念卡 → 03_概念卡`、`30_错题本 → 04_错题本`、`40_训练日志 → 05_训练日志` 逐文件搬移并同步更新 `sync_state` 与 `.canvas` 路径（目标冲突时跳过并记 warning，绝不覆盖用户文件）。

---

## 二、防覆盖铁律（保护用户手写笔记）

1. **YAML Frontmatter 合并**：
   - `learning-core` 仅更新系统托管键（`managed_by`, `type`, `title`, `concept_id`, `lecture_id`, `subject`, `subject_id`, `concept_ids`, `mastery_state`, `exam_weight`, `fsrs_stability`, `fsrs_difficulty`, `fsrs_due`, `jol_bias`, `source_ref`, `prerequisites`, `related_lecture_ids`, `demos`, `images`, `updated_at`）。
   - 用户手动添加的 `aliases`、自定义 `tags` 与任意自定义属性全部原样保留。
2. **Marker 托管块隔离**：
   - 仅替换以下配对标记之间的自动生成区：
     ```markdown
     <!-- learning-core:auto:start -->
     ... 系统托管内容 ...
     <!-- learning-core:auto:end -->
     ```
   - 标记之外的所有手写笔记、截图、心得批注 **100% 逐字节原样保留**。引导用户补充手写感悟时，提醒其写在 `<!-- learning-core:auto:end -->` 下方的 `## 个人笔记与批注` 区。
3. **无 Marker 预存文件保护**：若遇到用户提前手工建好的同名文件（无配对 marker），`sync_obsidian_vault` 绝不覆盖原正文，而是将托管块安全插入 Frontmatter 之后并保留全部原有内容。
4. **原生白板防覆盖与极简去杂乱（`00_知识地图.canvas`）**：
   - 采用 Obsidian 官方 JSON Canvas 1.0 格式（零第三方插件）：概念卡托管节点 ID 为 `lc:concept:<concept_id>`（指向 `03_概念卡/*.md`），讲义展区分组为 `lc:group:lectures`（顶部 `label: "课程讲义"`，内含 `lc:lecture:<lecture_id>` 卡片及同科目 `母讲义 → 派生/专题讲义` 托管短连线 `lc:edge:lecture:...`），概念先修连线为 `lc:edge:...`。**不在讲义与下方概念节点之间画跨区长斜线**（防白板变蜘蛛网；讲义↔概念关系已由双向 `[[...]]` 与 Obsidian 原生关系图谱完整覆盖）。
   - **极简防交叉排版**：采用 **Sugiyama 重心排序 + 传递归约（隐藏 `A→B→C` 时的冗余直连 `A→C`）**，宽间距卡片尺寸（`300×176`，步距 `440×240`）防长中文标题截断，**默认仅画非冗余先修主干（省略遮挡画面的易混黄线与 `"易混"` 标签）**；按掌握状态自动着色（`new` 默认灰 / `learning` 蓝青 `"5"` / `mastered` 绿 `"4"` / `fragile` 红 `"1"`）。
   - **二次同步 100% 保留用户布局与自建内容**：对已存在的 `lc:*` 托管节点原样保留用户在 Obsidian 中手动拖拽/缩放后的 `x / y / width / height`，仅刷新 `type`、`file` 路径与最新掌握度 `color`；所有用户新建的非 `lc:` 卡片与有效连线全部无损保留（若用户连线指向已删除的系统概念节点，会清理悬空边并记录 `warning`）。
   - **按需一键重排旧白板**：传 `sync_obsidian_vault(subject_id?, reset_canvas_layout=True)`（或在 Learning Studio 点「重排白板」）时，仅重置所有 `lc:*` 托管节点的坐标与默认尺寸（`300×176`）为最新清爽布局，**仍 100% 保留全部用户自建的非 `lc:` 节点与连线**。
   - 若现有 `.canvas` 文件 JSON 损坏无法解析，`sync_obsidian_vault` 绝不覆盖原文件，而是记录 `warning` 跳过保护。
5. **用户自由维护区（`01_资料索引/00_路线与必读清单.md`、`05_训练日志/`）、本地资料库（`01_资料索引/sources/`）与讲义托管区（`02_课程讲义/`、`06_附件/`）**：
   - `sync_obsidian_vault` 不会改写或删除 `01_资料索引/` 与 `05_训练日志/` 下的文件；`01_资料索引/00_路线与必读清单.md` 归用户自由维护，永不被覆盖（Learning Studio 的「参考资料库」会自动将其展示在顶部供只读预览并支持通过宿主浏览器点开外链）；`save_source_material` 仅向 `01_资料索引/sources/` 原子归档原件，并通过 `<!-- LEARNING_CORE:START -->` / `<!-- LEARNING_CORE:END -->` 刷新 `01_资料索引/00_资料库目录.md`。
   - `02_课程讲义/*.md` 通过 `save_lecture_note` 增量维护主线小节与默认折叠的追问深挖 Callout（`> [!question]- 追问深挖：<question>`），同样使用 `<!-- learning-core:auto:end -->` 保护底部手写批注；同步时自动在对应 `03_概念卡/*.md` 中注入 `## 关联讲义` 双向链接，并在同科目关联讲义（`related_lecture_ids`）之间自动维护对称 `## 关联讲义` wikilink。学完需要顺排编号时，先用 `rename_lectures(..., dry_run=true)` 预览规范化路径与碰撞检查，经用户确认后再以 `dry_run=false` 落盘：保持 `lecture_id` 不变、带崩溃恢复日志执行改名，自动刷新概念卡、关联讲义、`.canvas` 白板文件路径（100% 保留手拖坐标；损坏白板记 `warning` 跳过）与笔记区安全双链（支持大小写路径及表格转义管道符 `\|`，严格排除 `01_资料索引/`、`.obsidian/`、`.trash/`、`.git/`、代码块与 HTML `<code>/<pre>`）。多篇去重合并清理多余旧讲义时，先以 `delete_lectures(..., dry_run=true)` 预演并核对 `blocked_user_notes`，经确认后再移入 `vault/.trash/` 并按 `redirect_to` 重定向双链、更新白板与索引。
   - `06_附件/images/` 与 `06_附件/demos/` 通过 `save_learning_artifact` 写入，离线永久保留。

---

## 三、跨科目关系与 Obsidian 原生关系图谱（零第三方插件）

1. **关系融合来源**：SQLite `subject_edges`（显式 `prerequisite` 有向先修 / `related` 平行关联 + 简注 `note`）与跨科目 `concept_edges` 由内核 `subject_relations()` 统一融合汇总，同一科目对仅保留 1 条边不重复画线（显式先修强制校验无环；跨科概念推导若构成科目级环路则自动降级为 `related`；双向 `confusable` 概念对去重计数）。
2. **各科 `00_知识地图 - <科目名>.md` 双向 Hub 链接（原生 Graph View 核心）**：
   - `sync_obsidian_vault` 在每个科目的 `00_知识地图 - <科目名>.md` 写入 `## 关联科目`（按 `先修科目` / `后续延伸` / `平行关联` 分组），使用双向标准双链 `[[Projects/<folder>/00_知识地图 - <科目名>|<科目名>]]`（附简注与跨科概念关联计数），并将旧版 `00_知识地图.md` 无损自动迁移改名（100% 保留底部手写批注与自定义属性）；同时不再生成易引起图谱虚点的文件夹链接 `03_概念卡/`；
   - 仅同步单科（`sync_obsidian_vault(subject_id=X)`）时，会自动联动刷新**已落盘存在**的对端关联科目（含曾链接到 `X` 的对端）的知识地图，既避免陈旧链接，也不提前生成尚未同步科目的空壳死链地图。
   - **不额外生成根目录 `00_学科总览.canvas`**：在 Obsidian 按 `Ctrl+G` 打开**原生关系图谱（Graph View）**，在筛选框输入 `file:"00_知识地图 -"` 即可直接看到带中文科目名的纯净跨科目关系网（自动排除 `.canvas`）；打开任一科目的知识地图即可在局部关系图谱（Local Graph）中沿双向双链漫游关联学科。
3. **`00_Dashboard.md` 学科全景**：首页 `## 学科全景` 列出全部科目入口与掌握进度，并在存在科目关系或 `≥ 2` 个科目时附带科目级极简 Mermaid 图（`-->` 先修、`---` 关联）及 `file:"00_知识地图 -"` 筛选提示。

---

## 四、双栏错题本约定（`04_错题本/`）

每当某概念出现答错（`score <= 1`）或借助 L2+ 提示过关时，同步后会自动在 `04_错题本/` 中生成或追加「左错右正」双栏对比表：
- **左栏**：当时的错解摘录 / 卡壳点 + 错因标签（`concept_gap` / `prereq_forgotten` / `misconception` 等）+ JOL 把握度。
- **右栏**：正解关键步 + 考察点 + 关联 `[[前置概念]]` 双链 + 防复发检查点。
