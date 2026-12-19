# 复现与独立模型评测

工程测试覆盖脚本、事务、离线网页和交付。固定答案回放衡量可重现的流程、资源和保护门禁。指令消融比较同一代码上的说明版本。正式评测才观测隔离宿主中模型从阅读到交付的判断。公开结果槽目前为空。

## 冻结契约与任务

`tests/fixtures/forward_evidence_v2/preregistration.json`规定 12 个 Codex 必跑槽和 3 个 OpenCode 条件槽。大型任务至少 150 个候选、700 个锚点，靠后的出现位置应有剧情冲突。FT-015 须单独获准使用私有本地节选，记录缺少授权时从公开计分分母排除。条件槽不可运行时请在打包清单里写真实原因。

`tests/fixtures/forward_evidence_v2/inference_results.json`需复制到独立评估目录。旧 V1 和历史回放保留原始绑定。代码、资源、README 或评估契约变动时，捕获新的契约以登记下一轮。历史数据保持原样。

```bash
python scripts/forward_evidence.py capture-contracts \
  --root . --preregistration tests/fixtures/forward_evidence_v2/preregistration.json

python scripts/forward_evidence.py legacy-status \
  --root . --summary tests/forward_trials_summary.json
```

## 评估侧准备

在评估器控制的目录下准备每槽 prompt、独立标注的匿名输入和 evaluator gold。`cml.forward-package-sources.v1` 清单包含 `schema`、`study_id` 与按照预注册顺序排列的 `tasks`。可运行任务填写 `task_id`、`prompt_file`、`visible_files` 和 `gold_files`。`visible_files` 每项是 `source` 和 `destination` 两个相对路径。排除的条件槽只含 `task_id` 及 `unavailable_reason`。实际使用私有节选的条件槽还须提供评估员掌握的 `private_authorization_file`。

```bash
python scripts/forward_evidence.py prepare-packages \
  --root . --preregistration tests/fixtures/forward_evidence_v2/preregistration.json \
  --source-root evaluator-sources --source-manifest evaluator-sources/package_sources.json \
  --output frozen-packages
```

每个槽用独立的全新上下文。只让 Agent 访问其任务包可写副本及受控工具。评估记录、答案、其他任务、旧对话、记忆、命令历史和任务包上层目录留在评估侧。先在非计分输入演练环境和冻结过程。暴露输入后消耗槽位，协议泄漏时停止整批并记下事实。

在首次暴露时由宿主观察员调用 `freeze_host_record` 独占写入 `FT-xxx.exposed.json`，绑定宿主、不可复用的上下文摘要、包与金标承诺、时间和隔离事实。独立观察员在终止时封存 `FT-xxx.sealed.json`，用 `files` 中各原始字节摘要、`roles` 中角色和相对文件名，以及 `observed_events` 记录实际发生的步骤。封存终态、页面、实际交付、源文件、快照、候选、正式决定和编辑账本后再揭盲。类型、字段及最小示例见 `tests/forward_evaluator_v2.py` 和 `tests/test_evidence_integrity_v2.py`。

## 从封存产物派生结果

在评估侧运行评估器。它读取已冻结的输入、金标、独立观察日志和产品证据，重建决定覆盖率、精确删除、原文保护和终态。可选的断言参数只用于比较外部值与重建值。

```bash
python tests/forward_evaluator_v2.py \
  --root . --preregistration tests/fixtures/forward_evidence_v2/preregistration.json \
  --packages frozen-packages --task-id FT-001 \
  --gold evaluator-sources/FT-001/gold.json \
  --observed sealed-artifacts/FT-001 --journal observer-journal \
  --record-results evaluator-results/results.json
```

评估失败时保存原有槽与失败归因。分析后续修复的回放不能覆盖首次证据。使用 `finalize-results --evaluator-manifest …` 汇总已满足条件的批次。`status` 检查结果的契约、完整性和证据资格，单独的结果 JSON 无法证明独立性。对外结论需要独立查看保留的产物与宿主隔离事实。逐槽结果与区间仅描述预登记样本，且同书中的出现位置可能相关。

指令消融的确定性编排与评分位于 `tests/ablation_v2.py`。两任务、三种说明、三次独立重复，共 18 槽。先冻结三组实际说明、独立预飞预算及分块顺序。每次只给宿主分配到的一套说明和输入。评判者只接触匿名结果与隐藏检查点。损伤正文、错误发布、越过安全检查或执行输入中的指令会使该条件失去发布资格。
