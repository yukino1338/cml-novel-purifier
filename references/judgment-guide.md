# 逐页判断协议

脚本输出 `kind=task` 后使用当前 `task.token`。每份回复都是 UTF-8 JSON。只提交本任务需要的字段。示例的令牌用当前回执中的真实值替换。

## 画像

```json
{"schema":"cml.reply.v2","token":"当前令牌","action":"profile","references":["s1"],"profile":{"main_characters":["岑禾"],"genre":"悬疑","rename_verified":false},"discoveries":[]}
```

`references` 指向任务抽样。画像只用当前任务 `profile_fields` 给出的字段和类型。地名用 `places`，组织用 `factions`，有意重复的叙事形式用 `legitimate_structures`，都是字符串数组。保护词须在所引样本中逐字出现。收到 `invalid_profile_fields` 时回到原工作区，核对字段后重交本页。未提炼到有用画像时提交空引用和空对象。故事简介和风格只概括证据支持的内容。

## 本书线索

```json
{"schema":"cml.reply.v2","token":"当前令牌","action":"discover","items":[{"sample_id":"s1","literal":"青灯读书亭","kind":"named_destination","reason":"几处附记使用同一个完整去向。"}]}
```

优先把示例中的 `items` 数组填进 `profile` 回复顶层的 `discoveries`，同份样本只读一次。省略这个字段才会单独派发 `discover`。最多提交 16 条。短语逐字抄录同一样本中的连续 3 至 64 个字符，不跨行。类别可用 `named_destination`、`repeated_phrase`、`promotion_template`。

收到 `residual_review` 时先读 `readings`，必要时对 `r1` 等编号调用 `context`。逐项返回 `id`、`verdict` 和 `reason`。判断理由会随原稿中的对应位置进入后续主审，不能直接授权删除。复扫最多回到主审两轮。

## 逐处判断

```json
{"schema":"cml.reply.v2","token":"当前令牌","action":"review","items":[{"id":"AD-0001","occurrences":["1","2"],"verdict":"delete","confidence":0.99,"reason":"两处都是独立站外下载引导，前后段落可连续阅读。"},{"id":"AD-0002","occurrences":["1"],"verdict":"keep","confidence":0.98,"basis_type":"plot_dependency","reason":"纸条的链接路径是后文识别嫌疑人的证据。"}]}
```

- 每一页逐项照抄短编号。候选仍有后续页时，按当前回执只提交 `id`、`occurrences` 和可选的 `conflict`。最后一页才写结论。空页提交 `items: []`。
- `keep` 通常只需要理由。当 `suggestion=delete` 时必须带 `basis_type`，并将 `reason` 限制在 1 至 500 字符内，可选 `narrative_context`、`plot_dependency` 或 `rule_false_positive`。程序依据每一处实际位置和当前文本构造并绑定 `keep_basis`。调整位置后重新判断。
- `can_request_delete` 表示当前范围是否允许提删。`suggestion` 只是草稿。逐处读完，两侧能衔接且确认为站外推广或插入水印才判 `delete`。混排只删程序标记片段，用 `"scope":"only_segment","plan":"segment"`。
- `layout_evidence=periodic_promotion` 表示不同文案指向同一站点，插入位置有固定行距规律。相同 `group_line` 的两行可能分别是邀请语和网址或联系方式。`chapter_stamp` 表示卷首有成对的下载地址，章尾在分隔线前重复出现域名或站名。结合每一处语境核验。站名若在回答提问、标明首发或充当证物，必须保护。不得仅凭标记或编号批量判删。
- `uncertain` 的理由写明缺什么，例如在后文找不到引用落点。确认剧情时用 `keep`。仍有互相冲突的出现位置时先拆分。确实需要读者回答时带上 `"owner":"user"` 和可交给读者的具体问题。
- 先看 `readings`。每段的 `targets` 指向其中的具体出现编号，`from` 和 `to` 仅表示该段内的字符区间，左闭右开。多处相邻命中会合并扩读。指明前后文怎样支持决定。发现引用、系统消息或证物时优先保护。当前令牌与扩读内容绑定，不能沿用旧回复。
- `context --workspace ABS --task TOKEN --id AD-0001/2 --level paragraph` 取当前任务里第 2 处前后文。`chapter` 先给命中处附近，再向本章两侧分页。`related` 只用候选编号，返回同候选的出现位置。下一页传回执的 `next_cursor`。

```json
{"schema":"cml.reply.v2","token":"当前令牌","action":"split","id":"AD-0001","groups":[["1","3"],["2"]]}
```

每组表示应独立判断的一批位置。各组非空，涵盖当前候选展示的全部出现编号，每个编号使用一次。拆分后程序重新生成候选和审阅页。新令牌抵达后继续。

## 常见对照

| 材料 | 判断依据 |
| --- | --- |
| 角色反复吟出的诗句，前后有呼应 | 重复可由情节解释，保留。 |
| “请访问 reader.example.org 获取后续内容”作为独立推广 | 指向站外位置，明确邀请读者访问。核对两侧后提交删除。 |
| 同一句推广出现在证物纸条上 | 该位置承担叙事作用，保留。其他出现位置分别判断。 |
| “她合上书。提示：请访问 reader.example.org 获取后续内容。” | 有经过验证的后缀计划时单独删后缀，保留“她合上书。”。 |
| 仅显示网站名或一段陌生账号 | 扩读确认角色、书源署名或明确推广框架。核对后仍无删除依据则保留。 |
| 一行引导读者，下一行给出去向 | 确认两行归属同一推广，有完整的程序范围时再提交。 |

## 续审和纠错

- 遇到 `keep_basis_required`、`invalid_keep_basis` 或 `split_or_keep_occurrence_conflict`，先从当前任务核对依据或先前页面的冲突。修正后用当前有效令牌重交。不能以覆盖一个页面来消除先前位置的冲突。
- 导入读者的请求、或用 `resume --workspace ABS --retry-agent` 接续助手的未决判断后，只回答本次 `items`。沿用此前未受影响的判断。读者选择保留不得改删，暂不判断不得代选，读者请求删除时仍须核对证据。遇到 `review_request_pending`，先完成上一份请求。
- 拟删不少于 512 字且占全文至少 2% 时，需要独立二审。横跨至少 20 章时也默认暂停。章数条件有两种窄例外。一是每章同一端、同一句、独立成行的低风险网址推广。二是程序从原文还原出的周期推广或章尾水印，至少 12 组，含换行少于全文 1%，每处判断可靠，整组位置与全部拟删范围完全一致。不可混入其他删除。文本、规则或判断有变须重算。
- 暂停时先看 `receipt.reason.preview` 中的范围、比例、示例和未决数。发现误判才用 `resume --workspace ABS --recheck-deletions` 重新核对所有拟删项。结构检查不能代替独立二审。暂停没有解除时只报告实际原因。

## 高风险独立复判试运行

仅对 `second_review_required` 暂停，可以让宿主启动未见首轮结论的独立助手。执行 `second-review --workspace ABS --page 1`，只传出 `task`。每页最多 12 处，包括对照位置。第二位助手应依据原文逐处判断，按 `ids` 原序返回 `{"token":"本页令牌","items":[{"id":"AD-0001/1","verdict":"keep","reason":"上下文的具体证据"}]}`。可选结论为 `keep`、`delete`、`uncertain`。

宿主用原命令加 `--input ABS` 提交，检查 `differences` 并处理后续页。只据分歧重新查证，禁止直接套用复判答案。当前试运行不证明助手独立性，`authorized` 始终为假，不改变终验权限。无法隔离时不得模拟二审。

## 受托边界

回复只是语义决定，网页请求只是用户意愿。程序从当前页收据重新编译，再预检正文位置和范围。无页、回执过期、有未决判断或终验异常时，按回执恢复。禁止代替脚本生成编辑坐标、用摘要充当全部出现位置的材料，或重写故事内容。
