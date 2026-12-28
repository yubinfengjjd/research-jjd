# 工具接口

submission_guard 仅用 Python 标准库；从本技能目录执行下例，用环境配置的真实 Python 替换 `python`。每个命令支持 `--help`。过程记录由调用者保存，不写进干净材料目录，不覆盖已有记录。

```text
python scripts/submission_guard.py snapshot SOURCE.docx
python scripts/submission_guard.py compare BASELINE.json SOURCE.docx ADAPTED.docx
python scripts/submission_guard.py assess RECORD.json
python scripts/submission_guard.py titles TITLE_CHECK.json DELIVERABLE_DIR ALLOWLIST.json
python scripts/submission_guard.py package DELIVERABLE_DIR ALLOWLIST.json NEW_PACKAGE.zip
```

Editorial-QA 按 `editorial-qa-protocol` E3 只读清单分步核对。仅作者或 SCI-Writer 可执行 `package`。

输出 UTF-8 JSON 到 stdout。snapshot 的 JSON 原样保存为 BASELINE；含原件 sha256、Word XML story 的有序引用（完整 citationItems、citationID）、bibliography JSON 与标准化缓存、原始 citation_displays。引用显示不参与身份比较，数字/作者年制均接受。段落/run 拆分和通常的引号/横线/空白变化不影响 bibliography 检查。本文缓存不验证科学正确性；字段模式不支持、JSON 损坏、简单/嵌套 Zotero 字段、字段结构不完整均报错。影响字段的修订祖先（删除/移出/插入/移入）也报错，覆盖 begin/separate/end、拆分指令和缓存，不依赖修订子树是否单独含有 ZOTERO 字样；不声称部分通过。compare 检查原件 hash 与字段语义，不能证明正文数值/版面保持。

compare 通过退出 0、检测到破坏退出 1；assess 有缺口退出 1、pending_author 退出 0；解析/路径/不支持错误退出 2。package 创建新 ZIP 并输出文件清单；绝不覆盖已有 ZIP。所有检查都不读写 Zotero 库。

RECORD 的实际结构：

```json
{
  "facts": [
    {"name": "ethics", "required": true, "value": "supplied statement",
     "source": "source document and exact locator",
     "confirmation": {"by": "confirming author", "evidence": "actual response locator"}}
  ],
  "requirements": [
    {"name": "article-type rule", "url": "https://example.org/official-guide",
     "access_date": "2026-10-19", "provenance": "official",
     "verification": "current", "resolved": true}
  ],
  "generative_ai": {
    "journal_requirement_source": "Example journal guide, AI policy, section 3",
    "actual_use_confirmed": true,
    "declaration_location": "Manuscript, Declarations, paragraph 2"
  },
  "conflicts": [],
  "checks": {"preservation": "pass", "visual": "pass", "word_refresh": "pending"}
}
```

这是结构示例，不是可套入稿件的声明。facts 必须枚举本稿所有适用必需事实，required=false 的真实不适用理由另存记录。value 可为字符串、数字或布尔：有来源和实际确认的 false（如无利益冲突）/0（如零资助）均为有效值；缺失、null、空白字符串或空容器产生缺口。source、confirmation.by/evidence 须为非空白文字定位，confirmation 不能只写 true。事实来源/确认必须由实际材料和作者回复支撑；模型不得自己制造。requirements 的 verification 可为 current（实际在线核验）、supplied_official（作者提供的官方指南，注明日期/局限）或 unavailable（失败/待核）；后者产生缺口。url 须为有合法主机名的 HTTP(S) URL，空主机、空白和错误端口均形成具体 url 缺口；不进行联网认证。`access_date` 填真实访问日期；指南版本/原文定位保存在配套要求表。`resolved` 表示该条已满足且有证据，不是仅取得网页。实际使用须包含 general、article-type 及适用 reporting 的要求，示例不是完整清单。

`actual_use_confirmed` 为 `true` 表示作者确认使用过生成式 AI，`false` 表示作者确认没有使用。尚未核实应保留缺口。若作者确认未使用且期刊明确无需声明，可将上例的 `generative_ai` 替换为以下合成示例中的对象，写明依据和不适用理由。

```json
{
  "generative_ai": {
    "journal_requirement_source": "Example journal guide, section 3, disclosure required only for use",
    "actual_use_confirmed": false,
    "declaration_location": "Not applicable under section 3 because the author confirmed no use"
  }
}
```

word_refresh 仅在源稿确无原生引用字段且本次不改变引用集成时可 not_applicable；否则 pending/pass/fail 取实际验收。对字段保护工具不能覆盖的合法引用样式变更保留 compare 失败及独立的字段/文献表核查和作者 Refresh 证据，不伪造 pass。记录工具不会验证这些外部事实，也不能授予就绪状态。

ALLOWLIST 是 JSON 数组：`[{"path":"adapted.docx","kind":"manuscript"}]`。path 必须为交付目录内相对路径。kind 仅接受 manuscript、title_page、statements、cover_letter、checklist、figure、attachment、changes、requirements、pending。每项必须实际核实为投稿材料，attachment 不能借作隐私文件通道。脚本拒绝越界、符号链接、过程/隐私目录、非材料扩展名和重复条目，但不是内容隐私扫描器。

## 题名的独立机械检查

`titles`读取实际交付文件，不写入文件、不联网、不改Zotero。返回`ok`、`draft/pending_author`、具体`gaps`、登记标题及实际位置的计数、已读文件SHA256。通过退出0，有未决项退出1，路径/解析/不支持错误退出2；无论哪种结果都不授予投稿或题名批准。源稿保护仍独立运行snapshot/compare，普通assess不能代替本检查。

TITLE_CHECK示例（合成数据，不代表真实期刊核验或作者选择）：

```json
{
  "original_title": "Retinal imaging in diabetes: a retrospective study",
  "full_title": "Retinal imaging in diabetes: a retrospective study",
  "decision": {
    "mode": "retain",
    "reason": "原标题与实际研究设计、主要证据及适用要求相符，证据定位另存审阅记录"
  },
  "requirements": {
    "verification": "current",
    "url": "https://example.org/author-guide",
    "access_date": "2026-11-12",
    "locator": "本例是合成条款，实际运行必须改为已读取的官方条款定位",
    "full_limits": {"max_words": 15, "max_characters": 100},
    "short_required": false
  },
  "targets": [
    {"path": "adapted.docx", "role": "full", "paragraph": 1},
    {"path": "title-page.docx", "role": "full", "paragraph": 1},
    {"path": "letter.md", "role": "full", "paragraph": 2,
      "prefix": "We submit “", "suffix": "”."}
  ]
}
```

- ALLOWLIST与打包使用同一清单，不为运行检查而另造缺少文件的精简清单；所有kind为manuscript/title_page/cover_letter的实际文件须有可见完整标题位置。没有要求的文件不新增。不能把只含元数据的位置当作可见标题位置。
- 支持DOCX指定story中的一基`w:p`序号（包括表内段落，默认`word/document.xml`；还支持`word/headerN.xml`/`word/footerN.xml`），或UTF-8 MD/TXT按空行分隔的一基段落。信中嵌入题名用prefix/suffix声明上下文；比较指定段落，不在全文搜索一个匹配就放行。确实存储论文题名的DOCX元数据可另给`location: metadata_title`，不指定paragraph。
- 如需短标题，增加`short_title`、`short_limits`（位于requirements）、对应`role: short`的实际位置。短标题是否必需未知时用`short_required: null`并保持待核。仅给出短标题字符串而未定位实际文件也不能通过。
- `full_limits/short_limits`的max_words、max_characters是正整数或null。null仅在实际已核实无明文限制时使用；未知规则用unavailable和缺口表示，不能拿null掩盖未核查。默认空白分词（连字符词为一个词），字符按Unicode码位且含空格；也检查实际位置的标题片段，防止输入中删空格后假称符合限制。期刊另有算法时须额外核算、保存证据，当前脚本不假装覆盖不同算法。
- 保留原标题时mode=retain并填写理由，完整题名必须与原标题相符。新题名选择使用author_selected或delegated，填写真实by/evidence来源；推荐本身不算选择。候选、中英语义与科学依据另存审阅记录，不由本脚本判断。`supplied_official`同原接口记录版本/来源及未在线核实的局限，unavailable产生待核项。
- 不支持的文件类型、无法定位的字段/段落和含未解决修订的题名须如实记录失败；必要时用适用文档工具补做有定位的人工检查，保留原失败和独立证据，不能修改脚本或重写输入伪造PASS。PDF等导出物还须核对实际渲染题名；脚本没有PDF题名解析能力。
- 此检查仅覆盖显式声明的位置和规则、记录完整性；仍须通读其他标题出现位置、核对稿件科学范围、实际作者选择及当前官方条款。过程输入/回执不放进干净投稿包。

## 本机作者工作台

第 13 步由 SCI-Writer 默认主动启动本地网页排座台。从技能目录运行，将主库指向获准使用的私密文件，源稿、单篇排座单和输出均用公开仓及技能目录之外的私密绝对路径。按下例将 PAPER.json 替换为该篇的 paper_authors.json，首次使用可尚不存在。开发测试只显式使用隔离合成数据，发现测试同样隔离。

```text
python scripts/author_desk.py serve --registry REGISTRY.json --paper PAPER.json --source SOURCE.docx --out PRIVATE_DIR
```

- 网页默认进入“单篇排座”。鼠标选人、拖拽排序、绑定单位、勾选共一和通讯，核对贡献建议后点击“保存排座单”生成 paper_authors.json。禁止在聊天中要求用户手打名单或按编号排座。缺资料可进入机构库或作者库补录。排座和批量建档不替代逐人确认。
- 仅监听 127.0.0.1 随机端口并自动打开浏览器，可加 `--no-browser` 后自行打开终端地址。Ctrl+C 停止服务。主库和排座单分别保存。遇到文件变化先保留未保存内容再刷新。
- 起点依次取指定单篇所在目录、源稿所在目录、稿件工作目录。主库优先 `--registry`，再查 `MEDPAPER_AUTHOR_REGISTRY` 指向的文件，最后从起点逐级向上找首个 `orca-research-company-config/shared/private-data/authors_registry.json`。单篇默认起点内 `paper_authors.json`，版本根默认单篇旁的 `author_drafts/`。从技能或公开仓根无参启动不会在其中默认保存排座或导出，请指定私密单篇或私密源稿。无库时用显式私密路径创建。
- UTF-8 主库 `authors_registry.json` 含整数 schema_version 1 和 affiliations[]、authors[]、grants[]。机构用 affiliation_id、name_en、department、hospital、university、city、province、postal_code、country、aliases_zh[]、notes。作者用 author_id、first_name、middle_name、last_name、name_zh、degrees[]、email、orcid、可选 corresponding_address、default_affiliation_ids[]、initials_override、notes。稳定 ID 为非空字符串，邮编为字符串，未知可选值用空串或空数组，基金数组可空。扩展字段保留。微信粘贴支持单人和多人。每人以姓名起行，邮箱可同行或另起一行，随后列 ORCID 和已登记的单位全称或别名。多人建议用空行分组，连续输入时每人须有邮箱。点击“逐人解析预览”，逐条修正并勾选核对后一次确认入库。歧义时拆开或修正原文再解析，勿将机构填作姓名。未绑定允许建档并列待办。
- UTF-8 单篇含 manuscript_title、short_title、blind_mode（single_blind 或 double_blind）、journal_preset 对象（affiliation_style 用 numeric 或 alpha，name_style 用 full 或 initials，hide_single_affiliation 为布尔）、contribution_style（credit_list、narrative 或 both）及有序 authors[]。每项含 author_id、布尔 co_first、corresponding。可用有序字符串数组 affiliations_override、contribution_roles_override 覆写，空数组明确清空，移除键恢复默认。新单默认 alpha，保留显式 numeric。按作者及所选机构顺序首次分配上标，拖动后重算。仅共用唯一机构可隐藏编号。缩写冲突回退全名，同名需核对。
- 署名的单位、共一 # 和通讯 * 合为一个上标（如 a,b,#,*）。按需紧跟共一与通讯说明、空行、逐行机构和独立加粗的 Corresponding author:。每位通讯作者使用全名、主库通讯地址和邮箱，地址空缺时取当篇首挂机构英文名，仍缺则提示待核。双盲主稿不写身份块，另检查全库通讯地址。标题页保留署名，禁止混投。
- 继承源稿 Normal、题名、独立摘要或引言标题的显式字体字号，缺省 Arial，正文 12 磅、题名 16 磅粗体、节标题 15 磅粗体、署名区 11 磅。单篇顶层布尔 show_draft_banner 默认 false，可在网页开启主稿文末提示。隐藏提示不改变草稿状态，未核的资助和利益冲突仍保留占位。逐人核对贡献与四项条件，查阅冻结快照的 todo 和 review。
- 按当前预览新建版本。要求正文首个可见段与登记题名相符。核对题名后至摘要或引言之间的署名边界，支持行内摘要。仅处理明确署名、声明占位行及与上版冻结文本和位置一致的生成块（新版另核主要字符格式，旧版无格式记录需人工比对）。复用导出稿须保留同版 materials 与 private 目录。署名或声明手改、额外同样式段、快照缺失或无法判定时停止生成，先保留修改并在另一副本人工核对。作者段内字段、摘要前未知段落、自由文本声明等需在另存副本中人工厘清。双盲仅处理主稿，清理核心属性，跨正文、页眉页脚等筛查全库已知完整姓名、联系方式、单位全称、别名、医院和大学。图像、未登记身份、缩写、自引、隐含线索、附件和元数据仍需人工核查。失败保留私密过程文件，不得投递。
- `private/` 含源稿副本、baseline.json、compare.json、paper_authors_resolved.json、Portal_QuickCopy.md、Portal_QuickCopy.csv 和 WeChat.txt。冻结记录含解析所用作者、单位、建议、待核项及源稿与材料 SHA-256。`materials/` 仅含 Manuscript.docx、Title_Page.docx 和 Cover_Letter_Snippet.md 草稿，后两者含身份，双盲时另交或排除。禁止整目录打包。流水线将版本根放在本轮过程区，核实后按需选入干净交付区，另行执行原有 titles、assess、package 和 Word/Refresh 核验。

## 流水线状态辅助

流水线辅助工具位于 `medpaper-pipeline/scripts/submission_state.py`：

```text
python scripts/submission_state.py PROJECT.md
python scripts/submission_state.py PROJECT.md --changed-stage 11
```

仅输出迁移后文本，不覆盖 PROJECT。先确保第 12 行存在（按 pipeline 约定迁移），再补第 13 行“未开始”；影响主稿的 0–11 步变化使已存在的 12/13 需返工，12 步变化使 13 需返工，13 的常规排版不修改上游。`--unaffected-main` 用于经实际判断确不影响主稿/引用的修改；其他下游科学状态仍由 pipeline 依赖关系管理。脚本从不设置“已确认”。

## 门户材料、离线演练与授权草稿辅助

从技能目录运行，Python 3.11+ 标准库。仅选已核定成品。过程文件和排座资料留在仓外私密目录。以下相对路径仅示意，替换为实际仓外路径，输出使用全新版本。详见[七步、红线与页面识别条件](elsevier-nse-portal.md)。

~~~text
python scripts/portal_bundle.py --source FINISHED --paper PRIVATE/paper_authors.json --registry PRIVATE/authors_registry.json --config PRIVATE/config.json --out PROJECT/06_submission/EXAMPLE/v1
python -B scripts/elsevier_nse_assist.py --payload PROJECT/06_submission/EXAMPLE/v1/portal_payload.json --from-step 1 --to-step 7 --dry-run
~~~

- 配置为 UTF-8 JSON。合成样板见 scripts/test_portal.py 的 fixture。必填 journal、journal_id、article_type、primary_id（当篇某一通讯 author_id）、abstract、keywords（有序字符串数组）、funding（确认文本）、classifications（有序数组）、classification_min、classification_max、data_answer、data_reason、data_statement、field、files 和 confirmed。后者仅在逐项核实、记录依据后设为 true，不能授予操作权。只支持 No、Other 和最多 200 字符的原文。尚无草稿时可省 draft_id，之后须用 --draft-id 指定已有草稿，不能改绑。
- 使用 paper_authors.json 时明确传 --registry 或配置内嵌 registry 对象，同排座台 schema_version 1。也可直接传 --paper PRIVATE/paper_authors_resolved.json 使用排座台当篇快照，此时不要同时指定主库。无默认发现。标题取 manuscript_title，逐席须提供已确认的 contribution_roles_override、英文名、邮箱和机构。机构需 name_en 和 city、country，或 name_en 与唯一 ringgold_match 文本。脚本不会使用建议角色代替确认。
- files 用[槽位原名](elsevier-nse-portal.md)作键，每个值为成品目录下直接文件名数组。两个必选槽各一份。仅复制白名单到 Upload_Ready，编号 01–09，同槽后续附件追加 _02 等序号。拒绝路径穿越、链接、重复内容和已有版本。人工核实实际文件内容和盲审要求，失败版本不得使用。
- 版本根的 `00_<Journal>_Portal_Paste_Sheet.md` 和 `portal_payload.json` 含联系方式，仅供私密核对，禁止上传。payload v1 记录槽位、文件名与 SHA-256、顺序作者和表单事实。离线计划核文件摘要，不调用浏览器。可用 --step 4 替代范围，不能混用。

只有作者已在本机 Orca 登录并明确授权本次目标草稿与步骤，才允许去掉 --dry-run。将 PAGE_ID 换为核对过的浏览器标签标识，DRAFT_ID 换为该稿编号。以下示例只授权辅助第 4 步。--authorized 仅记录调用方对当次授权的确认，不能自行取得作者同意。

~~~text
python -B scripts/elsevier_nse_assist.py --payload PROJECT/06_submission/EXAMPLE/v1/portal_payload.json --page PAGE_ID --draft-id DRAFT_ID --step 4 --authorized
~~~

授权范围可以用 --from-step 和 --to-step 限定，省略两端默认 1–7。退出码 2 表示停止，请核当前草稿与已保存内容，禁止自动重试。第 7 步完成后，只有 review 页七步均 Done 才打印含 draft_url、done 和 submitted=false 的私密 JSON 回执。按 --step 7 在 review 页可重新只读核验。回执不证明已投稿或已收件。
