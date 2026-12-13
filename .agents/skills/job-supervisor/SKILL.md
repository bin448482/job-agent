---
id: job-supervisor
name: Job Supervisor 岗位需求与差距分析
description: 基于本地已采集岗位样本和已确认画像，分析需求频率、证据缺口并给出简历调整方向。
tags:
  - job-market
  - resume
  - skill-gap
supports:
  - claude
  - codex
---

# Job Supervisor

## 何时使用

用户希望比较一批已采集岗位的常见技能、个人画像覆盖情况和补强优先级时使用。用户明确只分析一个已采集岗位时，CLI 会进入单 JD 模式。

## 输入与运行

确认用户关注的岗位方向；可选确认时间窗口、平台和地域。画像默认读取 `llm/profile/profile.local.json`，多人或多份画像时通过 `--profile` 指定。CLI 默认读取 `.env` 的数据库路径，不创建数据库。

JD 抽取结果和画像标签映射分别缓存。相同画像内容与词表版本会复用画像映射缓存；画像更新后或需要重新判断映射时，添加 `--refresh-profile-map`。`--refresh-extractions` 只刷新 JD 抽取，不刷新画像映射。

```text
python -m cli market analyze --title-contains 后端 --since 2026-09-01 --profile llm/profile/profile.local.json
```

按用户给出的条件添加 `--until`、`--platform boss|liepin`、`--location-contains` 或 `--max-jobs`。这些参数与 `--title-contains`、`--since` 一起筛选已经采集的岗位。只有用户要求检查模型连通性时才添加 `--probe-llm`；岗位抽取本身需要有效的 LLM 配置。

## 如何读报告

先看样本说明，确认条数、时间跨度、平台和筛选条件。再看需求分布与常见组合，然后查看固定 2×2 矩阵和 P0/P1/P2 优先补强列表。时间趋势仅在达到样本门槛时显示；薪资没有足够可解析样本时不会估算。N=1 报告只包含 JD 要求、逐条证据映射、简历调整方向和技能建议，不代表市场统计。

报告中的画像引用使用 `fact_id`。只能建议用户通过 `resume-interview` 核实或补充事实，并由用户确认后更新画像；不要把标签建议写成个人经历。

画像缺失时停止个人差距分析，先通过 `resume-interview` 建立并确认资料。

抽取失败时报告和结果会披露 `failed_jobs` 与错误码。失败条目不计入标签出现次数，但仍保留在语料分母中；不要把失败样本解释为“没有要求”。时间桶只统计抽取成功的岗位。

## 边界与隐私

本 skill 只读本机画像和既有岗位数据库，通过正式 CLI 生成忽略目录内的本地报告。它不发送消息、不操作设备、不修改画像，也不推断录用概率。样本说明会披露抽取成功/失败数和错误码；失败条目不计标签数但保留在语料分母中。样本仅代表已采集岗位，且不含投递或面试结果；不得将结论描述为全市场规律。对话中只给概括解读，并提醒完整报告保存在 `data/reports/` 忽略目录；不要复述或复制 JD、公司、画像或报告全文。

详细阈值、矩阵解释与示例见 [market-rubric.md](references/market-rubric.md)。
