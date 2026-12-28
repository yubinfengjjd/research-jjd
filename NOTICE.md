# NOTICE

research-jjd 以 MIT 许可证发布（见 `LICENSE`）。以下部分借用或参考了第三方项目：

| 来源 | 许可证 | 用在哪里 | 方式 |
|---|---|---|---|
| [taoge946/academic-figure-patterns](https://github.com/taoge946/academic-figure-patterns) | MIT | `stats.structure_strength`、超越曲线 / 配对散点 / 分箱中位数、规格 counterfactual 字段、反模式条目 | 改写，保留出处注释 |
| [JRBCH/spiffyplots](https://github.com/JRBCH/spiffyplots) | MIT | `figkit.journals` 的条目格式 | 格式参考，数值逐条复核 |
| [yinliang420/Scientific_Illustration](https://github.com/yinliang420/Scientific_Illustration) | MIT | `medfig-plan/scripts/spec_check.py` | 按思路重写 |
| [enesgul23/scientific-figure-skills](https://github.com/enesgul23/scientific-figure-skills) | MIT | 期刊条目 VERIFIED / ESTIMATED 状态 | 思路 |
| [O0000-code/SSCI-Plots](https://github.com/O0000-code/SSCI-Plots) | MIT | `compare.p_bracket` | 思路，改为精确 P 值 |
| [xiao-yuling/sci-figure](https://github.com/xiao-yuling/sci-figure) | MIT | Bland–Altman 图型、"红绿只表示方向"规则 | 思路，代码重写 |
| [senlanke/figures4papers](https://github.com/senlanke/figures4papers) | 未声明 | soft 主题的视觉风格 | 只借鉴风格，未使用其代码 |
| [myzhao0114-del/scientific-figure-skill](https://github.com/myzhao0114-del/scientific-figure-skill) | 未声明 | `medfig-plan/scripts/data_health.py` | 只借鉴思路，未使用其代码 |

## 包含的第三方技能

`scipilot-medimg-figure-skill/` 派生自 [Haojae/scipilot-figure-skill](https://github.com/Haojae/scipilot-figure-skill)
v2.1.0（commit `43098dd`，MIT，© 2026 Haojae），原许可证见 `scipilot-medimg-figure-skill/LICENSE`。
新增的医学影像 panel 脚本与文档、对上游文件的修改，逐项列在 `scipilot-medimg-figure-skill/NOTICE.md`；
继承文件的上游哈希见 `original_skill_hashes.txt`。`medfig-render` 的样式和导出调用它的脚本
（`setup_style.py`、`export_figure.py`、`check_figure.py` 等），由 `install.py` 一起安装。

## 医学写作技能（medical-sci-* / medpaper-pipeline）

`anti-defensive-writing/` 根据 [Adkid-Zephyr/anti-defensive-writing-Skill](https://github.com/Adkid-Zephyr/anti-defensive-writing-Skill)
提交 `82d31402caa0db1790026824399044538483171b` 中的 `skills/anti-defensive-writing/SKILL.md` 改编，补充医学稿件的证据保留要求。
MIT 许可保留在 `anti-defensive-writing/LICENSE`，来源与原文 SHA256 见 `anti-defensive-writing/.source.json`。
它是 `medical-sci-finalize` 须实际读取的本地依赖；下表中的医学适配继续作为证据保留边界。

| 来源 | 许可证 | 用在哪里 | 方式 |
|---|---|---|---|
| [Adkid-Zephyr/anti-defensive-writing-Skill](https://github.com/Adkid-Zephyr/anti-defensive-writing-Skill) | MIT（© 2026 Adkid-Zephyr；许可原文保留在 `medical-sci-finalize/references/polish-rules.md` 末尾） | `medical-sci-finalize/references/polish-rules.md` 的去防御性写作规则 | 改写为医学稿保守档，注明出处 |
| humanizer 技能 | 以来源仓库为准 | `medical-sci-finalize/references/polish-rules.md` 的去 AI 腔规则要点 | 仅摘要规则意旨 |
| academic-research-skills 插件 | 以来源仓库为准 | `medical-sci-finalize/references/polish-rules.md` 的写作质量与 anti-pattern 要点 | 仅摘录规则意旨 |

写作技能的其他规则来自本课题写作流程中积累的缺陷与修正，未包含上述来源之外的第三方代码。

## sci-figure-replica 来源材料

`sci-figure-replica/samples/post01/source/` 的公开帖子、图片及 `examples/` 内相应来源截图和归档代码保留原始出处，详见样本 `meta.json` 与各示例 README。第三方材料及其派生图像不因收录而变更许可证，不适用仓库 MIT 的重新授权。估读与合成数据保持原标识；这些例子不是新的研究观测。
