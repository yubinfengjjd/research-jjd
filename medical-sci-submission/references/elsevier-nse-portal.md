# Elsevier New Submission Experience（NSE）

本说明用于准备和合成演练，未在真实页面验证。期刊、文章类型、槽位、字段和分类限制以当次实页为准。经典 Editorial Manager（EM）可能从投稿入口弹窗跳转至 NSE。由作者先确认弹窗所属期刊、已登录身份和目标草稿。保留原页，禁止反复点击入口、按标签位置猜页或另建一稿。

## 六条红线

1. 准备、排座、打包和确认事实均不授予门户操作权。作者须对本次、指定草稿和步骤明确授权。
2. 作者在本机自行登录。不得索取、读取、记录或转发口令、验证码、令牌或会话。
3. 仅限指定页面、期刊、草稿和第 1–7 步的授权子集。每次动作前重新核页面和精确 URL，仅允许 https://submit.editorialmanager.com 的已核目标。跳页、换稿、步骤不符立即停。
4. 歧义、验证码、注册、验证、事实未定或无法核实状态时交还作者。不得猜基金、伦理、机构或数据声明。
5. 首次注册 Terms 由作者本人阅读并点击 Continue。所有条款、声明和利益冲突选项均由作者决定并操作，不得代勾无冲突。
6. review 只读核七步 Done。五个确认框和最终提交全部交给作者；不提供任何代提交动作。Done 仅表示步骤状态。

## 操作核对顺序

1. 确认 Article type，必要时选择后 Save and continue。已完成或已有草稿先续办，禁止重新创建。
2. Manuscript 和 Declaration of competing interests 必须是两个独立文档。可选 Cover letter、Highlights、Title page with author details、Supplementary material、Figure、Table、Graphical abstract。逐槽核文件名，完成信号是对应文件旁出现 Delete，绝不点击 Delete。已有同名文件先核版本，未完成先等待，每文件最多 90 秒。发现多余、重名或内容存疑立即停。extraction-in-progress 只等待 metadata，不重传。
3. 对照提取的标题、摘要、完整分号关键词。只修正差异并读回，特别注意末尾关键词丢失。
4. 按顺序核实作者、邮箱、机构及已确认 CRediT。已保存前缀必须完全匹配。Institution 限当前下拉 role=option，按机构英文名、国家、城市或明确的 ringgold_match 唯一匹配，滚至中间点击。每个 Contributor roles 重开并核已选，Writing 横线可等价。稿件保留多通讯，门户仅选已确认的一位。
5. 只填写确认的资助文本。出现新问题、基金关联或未确认的无资助选项时停。
6. 按该刊确认的分类上下限和精确名称选择，例如 3–5 项。
7. 仅当作者明确确认 No → Other 时使用该路径。原样填写不超过 200 字符的数据声明及精确领域。遇其他路径交还作者。

若作者已收到收件确认但出现 FileNotAvailable.txt，可能是 Ingest 延迟。先查看 Reference Checking Results/MaRS，再等 5–10 分钟复查合并 PDF。仍异常请作者保留收件凭据并联系编辑部，绝不自动重投。

## 页面识别条件与停止后的处理

先按[工具接口](helpers.md)离线核对本地包。作者在本机打开目标草稿，确认授权范围，并在本地用 `orca browser tab list --json` 确认对应的 browserPageId。不要发送标签清单、页面快照或登录信息。用 `--page` 锁定标签，每个动作重读状态并传精确的 `--expect-url`。脚本不代开投稿入口、不创建草稿、不跳页。

- 本版识别 HTTPS 目标域名上的 `/<journal_id>/<draft_id>`，也允许在两者之间有 `submission/` 或 `submissions/`。可带与当前页相同的路径尾段 article-type、files、extraction-in-progress、metadata、authors、funding、classifications、data 或 review。含其他路径、查询参数或片段时停止。还须核对可见期刊名、登录后的登出入口、唯一主区域的英文标题及步骤 Done 标识。
- 只处理可唯一定位且有固定 id 的英文标签控件。下拉需通过 aria-controls 关联唯一可见的 listbox 和 role=option。上传列表须可按文件名和类型区分各行。作者列表须能读回分项姓名、邮箱、机构和角色。未识别的布局、机构联想缺少必要的国家或城市、弹窗、未决选择或无法核准的保存状态都交回作者。签署条款、确认声明及提交按钮均不在动作清单内。
- 保存后仅观察下一页和上一步 Done。即使只运行一个步骤，也不会在下一页继续写入。中断后人工核验远端版本和作者顺序，按当前页选 --step 或 --from-step 续办。脚本不能凭相同文件名判断远端字节是否相同。若停在未保存的作者编辑框，先由作者检查处理。
- 开发验收用 scripts/test_portal.py 的虚构夹具和模拟 Orca 命令返回值，未通过真实期刊页面验证。期刊界面、字段或流程与以上条件不同，保留已保存内容，按实页由作者处理。
