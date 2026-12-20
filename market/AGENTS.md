# market/ 目录指南

## 目录职责

提供 Job Supervisor 样本池市场分析的数据与报告层，包含只读语料、版本化词表、纯函数聚合和确定性 Markdown / 自包含 HTML 渲染；正式 CLI 编排位于 `cli/commands/market.py`，LLM 语义抽取由 `llm/market_extract.py` 负责。

## 文件职责

- `__init__.py`：包用途说明。
- `corpus.py`：只读访问既有 SQLite `jobs` 表，按条件筛选、去重、排除短文本，返回统计与 JSONL 文本。
- `taxonomy.py`：读取版本化 taxonomy JSON，验证标签/别名唯一性与可选中文展示释义，并执行大小写与空白归一；`display_glossary` 提供报告消费的标签显示名和通用说明。
- `aggregate.py`：纯函数计算岗位标签频率、must/nice、占比、共现、自然月门槛与画像缺口矩阵；不执行 I/O。
- `report.py`：纯函数渲染市场报告（Markdown 与单文件自包含 HTML）及单 JD Markdown 报告，不访问文件、模型或数据库。`_derive()` 提供渲染器共用的排序、2×2 分组与简历方向视图，保证数字同源；`build_report_brief()` 保留既有字段并新增可选中文词表释义、可读展示字段、组合洞察及优先级关联（均由既有统计推导，不含 JD、公司或聊天正文）；`verify_model_html()` 校验文档形状、显式标签与属性白名单、仅本地锚点链接、CSS 资源语法、标签闭合、九个必需章节与摘要数字/标签原样保留；HTML parser 解码属性实体后再校验，CSS 检查先规范化转义。程序 HTML 采用暖米色编辑部纸张视觉（暖米色底、衬线标题、sticky 锚点导航、双栏报头与 cover-plate、panel/两列/行动卡/深色页脚等组件），封面标题与副标题按样板页节奏收敛、KPI 区以细线替代粗绿边、cover-plate 内边距与图注更精致；使用内联 CSS、响应式单列与打印样式，使用内联 SVG 需求分布与 3×3 四象限矩阵（高频门槛保留，“需求高 × 证据缺失”格为浅红底淡红边框）；第 2 节以文字洞察卡解释组合并折叠其余明细；第 4 节仅为已有数据生成薪资/级别/领域子块，级别/领域以响应式紧凑计数卡直接展示，计数卡最小列宽按常见 7 字中文级别名留足、数字不折行、超长名安全换行，单次项仅在存在多项主项且单次项达到 4 项时折叠，全为单次项或数量较少时直接展示，无数据时不写占位或折叠；需求条形图标签列按显示名内容自适应宽度，避免长标签被截断；散点图标签按确定性避让错开且保留全部数据标签与横坐标语义；封面标题以受控语义换行与 text-wrap:balance 避免“个人差距报告”被拆行；打印去除阴影与背景；不引入脚本或外部资源。
- CLI JD 抽取缓存由 `cli/commands/market.py` 在抽取循环结束后原子写入；画像映射按 profile revision、taxonomy 版本和六个事实字段内容寻址，缓存为 `data/market/cache/profile_tags.jsonl`，读取时坏行/非法映射视为未命中，成功后立即原子写入。`--refresh-extractions` 与 `--refresh-profile-map` 相互独立；映射对无效映射和可恢复 LLM 请求错误最多重试一次，失败不覆盖旧映射缓存。
- 市场报告将级别与领域分为独立 Markdown 表；简历调整方向可显示程序已有的事实主题和 `fact_id`，缺主题时只显示 ID。CLI 市场模式固定同时写 `.md` 与同名 `.html`，HTML 节次与 Markdown 同为 0–8；CLI 将 taxonomy 中文释义传给 brief 和程序 HTML，缺省直接调用仍以规范 tag 作显示名。HTML 默认用程序模板确定性生成（`--html-style default`）：CLI 直接写出并返回 `report_html`，`html_brief`/`html_target` 为 null；`--html-style agent` 才交外部 agent 按摘要生成，CLI 只写 `*.brief.json` 与 `html_target`，由 `market html-verify` 调用 `verify_model_html` 校验后才采用；`--html-style model` 仍由 CLI 调模型、失败或不合格时回退程序模板并披露原因码。程序 HTML 用暖米色编辑部纸张视觉、可读标签中文名、组合洞察卡片、折叠明细及缺口矩阵；不调用模型、不改变统计和校验合同。单 JD（N=1）模式仍只写 Markdown。

## 边界与限制

- 数据库通过 `open_db(initialize=False, create=False)` 打开，并启用 `query_only`；缺失库返回 `database_unavailable`，不创建库。
- 时间范围按岗位 `first_seen_at` 过滤；此模块不提供默认时间窗口。
- 单样本 `N=1` 使用 `single` 预检状态；空样本及 `2..19` 为 `insufficient`，`N>=20` 为 `ok`。
- taxonomy v0 是通用种子词表，尚待用户确认；别名只按字面归一，不做语义合并。
- 聚合只消费程序已校验的抽取对象；需求级别使用 `max(5, ceil(0.15N))` / `max(3, ceil(0.08N))`，趋势默认至少 3 个自然月、每月 20 个职位、每标签每月 5 次。
- 报告仅使用传入的语料、聚合统计和事实 ID；第 0 节披露抽取成功/失败数、唯一错误码及占比分母，趋势只计抽取成功岗位；薪资统计未启用时不估算也不生成薪资占位，第 4 节无数据的子块直接省略；有数据时级别/领域直接展示紧凑计数，单次项仅在与多项主项并存且数量较多时折叠。模型设计页面的输入同样是这份摘要，只含标签、计数与事实 ID，不含 JD、公司或聊天正文；页面校验失败即回退程序模板，不把模型输出当作数据来源。其可读性核对属本机目视检查，不构成验收。T1–T3 已离线实施，taxonomy v0 待用户确认；不构成真实样本池或实机验收。

## 验证

在仓库根目录运行 `python -m unittest discover -s tests/test_market -v`、`python -c "import market.report, cli.commands.market"` 和 `python -m cli market analyze --help`。CLI 合成端到端使用临时库、画像和 fake transport；`test_report.py` 额外断言 HTML 自包含、暖米色编辑部样式 token、9 个锚点章节、内联 SVG 图表、浅红高频热格、第 4 节紧凑计数与单次项折叠条件、空子块省略、计数卡最小列宽与数字不折行、散点图标签不重叠且不丢标签、条形图长标签不截断、打印去阴影、无障碍跳转/聚焦/语义、无动画/渐变、无外部引用及标签转义。
