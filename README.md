# 中文小说去广告 · Novel Purifier

[![CI](https://github.com/yukino1338/cml-novel-purifier/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/yukino1338/cml-novel-purifier/actions/workflows/ci.yml)　[下载最新版本](https://github.com/yukino1338/cml-novel-purifier/releases/latest) · [56 秒演示（MP4）](https://github.com/yukino1338/cml-novel-purifier/releases/download/v0.3.0/novel-purifier-demo.mp4) · [工作原理](#给-agent-和开发者)

**给 AI 一本 TXT，拿回一份可以直接读的清洗稿。** 助手逐处核对广告和水印，本地脚本只改证据充分的位置。保留原书、分段和作者原话。默认由助手完成判断，你不用翻几百条疑似广告。

![原创样本《江渡》清洗前后。独立的更新提示被移除，写在证物纸条上的同一句话得到保留](docs/images/hero.webp)

图中的《江渡》是专为测试写的短篇。另用两部长篇小说实测，助手独立完成了清洗，分别去掉 421 行和 139 行广告及水印。两份清洗稿都与核对过的参考稿逐字节一致。这两本书也用于改进规则，结果仅代表这次测试。

## 第一次用，复制这段话

发给**能在你电脑上读写文件、运行命令的 AI 助手**，例如 Codex 的本地项目对话。普通网页聊天无法替你打开本机文件夹。脚本离线运行，云端助手会接触它读取的小说片段。请先确认你有权这样处理这本书。

```text
请用小说去广告 Skill 帮我清洗一本中文 TXT 小说。

优先使用本机已有的完整项目。若没有，请从
https://github.com/yukino1338/cml-novel-purifier.git
安装到新的用户目录，不覆盖文件。读 SKILL.md，确认有 scripts/workflow.py 和可用的 Python。

我没给路径时，请用 workflow.py init 在工具外准备任务目录，打开输入文件夹，
告诉我放书和取稿的绝对路径。等我说“放好了”，再用 workflow.py inputs 看这个目录。
只有一本就开始，多本让我选。我给了路径就只处理那本。不搜索磁盘，不另行上传。

请你读上下文，独立判断广告和水印。没有充分依据就保留原文，别让我逐条审核。
保留剧情和排版，复扫并验证后另存 UTF-8 TXT。打开结果目录，把清洗稿和开始页发给我。
顺便提醒我可能缺章、重号或重复的地方，先别改章节。不要在网上找补稿。
如果安全检查没有通过，说明原因和下一步。只有我主动要求时，再教我提交复核请求。
```

然后你只要**把 TXT 放进去，回到同一个对话说“放好了”**。如果已经知道文件位置，可以在提示词最后加一句“书在……”并粘贴完整路径。

已经能调用 Skill 时，一句话就够了。

> 用 $cml-novel-purifier 清洗这本 TXT。请保留分段，完成后打开结果目录。

## 清洗稿在哪里

点助手发来的**清洗稿**就能读。想看删了哪句，点**复核页**。同一本书处理过几次，可以从**开始页**找到上次成功的版本。

| 你要做的事 | 打开这里 |
| --- | --- |
| 放入原书 | 任务目录里的 `待清洗_Input` |
| 找这本书 | `小说清洗结果_Novel-Purifier` 下对应的书名目录 |
| 找到最新进度和上次清洗稿 | 书名目录里的 `00_从这里开始_Start-Here.html` |
| 看改动或处理疑问 | 本次结果目录里的 `01_查看结果_Review.html` |
| 直接阅读 | 本次结果目录里的 `02_清洗后_Cleaned.txt` |

默认生成 UTF-8 TXT。可以改说“只要 EPUB”“只要 Markdown”或“再加一份 EPUB”。只有验证和交付都成功，本次目录里才会出现新稿。没弹出文件夹时，直接点助手给的完整路径。

## 广告插在一个词中间，也能删吗？

> 清洗前　她把窗**【请搜索「XX书阁」继续看】**户轻轻关上。
>
> 清洗后　她把窗户轻轻关上。

这句来自[可重跑的 14 组示例](tests/test_promotion_boundaries_v5.py)。它们涵盖句中插入、站名变化、无网址引流、跨行推广和全角字符等写法，也检查相同文字出现在剧情里的情况。遇到边界不清的插入，助手会保留有疑问的正文。

## 如果发现少了一章

清洗时会顺带检查章号跳跃、重号和重复正文。跳号可能来自分卷或标题排版，助手会告诉你去哪里核对。默认不会改章号、重排情节或删除重复段落。

- 章号和标题断开时，可以说“只修有把握的章节换行，另存一份”。
- 找到缺章原文后，可以说“这是我找回的第 12 章，请核对后插在第 13 章前面”。附上这一章的 UTF-8 TXT。助手会检查两侧章节和补稿，再给你一份新文件。位置有疑问时会停下。助手不会自行搜索或续写。

修订只针对单独的 TXT 副本，可以[按记录回退](references/chapters.md)。

## 想自己核对时

正常交稿后，点复核页就能看改动。如果你想在交稿前亲自选，可以提前说“拿不准的几处留给我看”。同一句出现多次时，切换位置就能读到各处的上下文。

![桌面复核。目录按章节定位，正文只标记允许删除的那一段，可以切换到处理后预览](docs/images/review-desktop.webp)

1. **读高亮前后两句。** 像剧情就选“保留”。如果一行里只有后半句是广告，点“查看处理后”确认衔接，再选“仅删高亮”。只有整段都能安全删除时，才可以选“删除整段”。
2. **拿不准就选“暂不判断”。** 写一句缺什么线索，这一轮会保持待复核。想稍后再看，点“保存进度”，回到同一份页面用“恢复进度”打开。
3. **点“复制复核请求”，粘贴回原对话。** 也可以点“下载复核请求”，把 `review-request-…json` 文件或它的完整路径发给助手。助手核对后才会应用选择。保存进度、复制或下载本身都不会提交。

没有疑问时，无需打开网页。页面里的选择不会直接改动小说。备注会随复核请求交给助手。

## 遇到问题，直接这样说

| 情况 | 发给助手的话 |
| --- | --- |
| 电脑没法注册 Skill | 请用完整项目里的 SKILL.md 和脚本直接处理。 |
| 中断或没有生成新稿 | 请从这本书保存的进度继续，告诉我现在卡在哪一步。 |
| 显示还需 AI 处理 | 请调出前后文，把上次没查清的几处核对完。 |
| 乱码或安全停止 | 请先检查停止原因和原始编码，保留原件，告诉我可以怎样处理。 |
| 某句话其实是剧情 | 请恢复第八章纸条上的那句话，重新验证后给我新稿。 |

## 一句话出现两次，为什么只删一次

《江渡》里，章节中间的一行更新提示打断了渡口的对话。后面完全相同的一行写在纸条上，下一句点明那是物证。这个示例把两处分别判断。脚本校验的对象是**这一次出现的位置、对应的文字和允许删除的范围**。你可以在清洗稿里搜到那张纸条。

| 环节 | 具体做法 |
| --- | --- |
| 找线索 | 从原稿留存字节快照。结合章节、人物和书内反复出现的格式，查找网址变体、水印、跨行引流和正文混排。 |
| 作判断 | AI 阅读每处上下文。用途不同就拆分。只出现一个站名、账号或反复吟出的诗句，不能据此删除。 |
| 控制范围 | 脚本复核去向、推广意图、原文位置和片段边界。来源、位置或复核版本冲突时中止写入。 |
| 最终核对 | 独立复扫残留，重放改动，核对来源与产物。保留逐处回退所需的记录。章节默认只检查，屏蔽词只报告。 |

**短篇也有保护。** 如果删减超过全文的 8%，或某章少了超过 500 字且缩短超过 20%，最终检查会暂停交稿。请先让助手说明哪几处触发了保护，原书仍在原处。

**跨章水印怎么处理？** 有的下载站隔一段就插一则推广，换用全角网址，或把联系方式另起一行。也有的在每章分隔线前留下站名。程序从整书核对插入规律和去向，AI 再逐处检查有没有剧情用途。同一个站名出现在对话、署名或证物里，单凭重复次数不能删。

高风险批量删除会暂停。支持隔离会话的宿主可以把原文片段交给另一位助手独立判断，逐处对照分歧。复判目前只记录观察结果，不能解锁高风险删除。发现首轮误判后可以从原稿重新核查。适用条件见[判断指南](references/judgment-guide.md)。

## 给 Agent 和开发者

![从原书到清洗稿。本机留存原书，AI 提取线索并逐处读上下文，脚本核验范围、重放与复扫。新线索回原稿复查，风险未解除就暂停交付。](docs/images/workflow.webp)

`scripts/workflow.py` 用 JSON 回执驱动整个流程。脚本负责定位和写入，Agent 负责判断一句话在故事里的作用。

1. **接收原稿。** `start` 留存原始字节，识别编码并定位章节。Agent 只需读一遍抽样，在 `profile` 里一起提交人物、组织和推广线索。
2. **逐处判断。** `review` 为混排、远处引用等情况附上前后各最多 1,024 字，合并相邻区间。未决项可自动扩读一次。`context` 支持从命中位置向章首和章尾翻页，也能对照其他位置。同句不同用途可先用 `split` 拆分。
3. **验证交付。** 脚本核对原文位置、删除依据和允许修改的范围，重放改动并独立复扫。发现新线索时回到工作稿重新判断。只有 `receipt.status=completed` 时才把 `primary_output` 当作本次清洗稿。中断后用 `status` 查询、`resume` 接续。

- [Skill 执行入口](SKILL.md) · [判断指南](references/judgment-guide.md) · [广告证据](references/ad-patterns.md)
- [输入、编码与保真](references/text-input-contract.md) · [性能复现](references/performance.md) · [独立评测协议](references/forward-evidence-protocol.md)

运行清洗需要 Python 3.11–3.14。默认 TXT 是 UTF-8 无 BOM，原输入字节保存在不可变快照里。Markdown 和基础 EPUB3 由明确的格式请求选择。Chromium、覆盖率工具和格式检查依赖用于开发验证。

<details>
<summary>安装、流程入口与验证命令</summary>

```bash
git clone https://github.com/yukino1338/cml-novel-purifier.git
cd cml-novel-purifier
python --version
python scripts/workflow.py --help
python scripts/workflow.py init --help
python scripts/workflow.py start --help
python scripts/workflow.py resume --help
```

用 `import-review` 导入读者的复核请求。默认输出 TXT。增加 EPUB 传 `--format txt --format epub`，只要 EPUB 传 `--format epub`，只要 Markdown 传 `--format markdown`。

```bash
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
python -m compileall -q scripts tests
python -m ruff check scripts tests
python -m coverage run --branch -m unittest discover -s tests -p "test*.py"
python -m coverage combine
python -m coverage json -o coverage.json
python scripts/check_coverage.py coverage.json
python tests/render_readme_images.py --check
python scripts/check_release.py
```

</details>

插图对照和页面由合成样本及固定判断生成，可用上面的命令复验。正式独立模型评测尚未完成。另附[窄窗口预览](docs/images/review-mobile.webp)。

## 数据、用途和许可

输入、内部工作区以及结果放在本机的任务目录。离线页面无需网络、在线字体或账号。云端助手处理的片段遵循其服务的数据政策。转交复核附件前请检查其中的自填备注。

本工具面向有权处理的本地 TXT。项目不提供小说下载、DRM 绕过或云同步。小说内容版权归各自权利人所有。

本项目采用 [PolyForm Noncommercial License 1.0.0](LICENSE.txt)。个人非商业使用及分享依照许可证条款。分享时请随附许可证文本或许可证网址，并保留其中的 Required Notice。
