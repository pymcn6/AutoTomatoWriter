# 第三方项目与许可

AutoTomatoWriter 的整合代码以 MIT 许可发布。以下项目提供方法、流程或接口参考。

## chinese-novelist-skill

- 作者：[PenglongHuang](https://github.com/PenglongHuang)
- 来源：https://github.com/PenglongHuang/chinese-novelist-skill
- 许可：MIT，Copyright (c) 2026 PenglongHuang
- 使用方式：内嵌并调用其写作流程参考、章节模板、字数检查脚本和项目校验脚本。原许可全文保存在 `backend/upstream/novelist/LICENSE`。

## tomato-writer-mcp

- 作者：[fuhei](https://github.com/fuhei)
- 来源：https://github.com/fuhei/tomato-writer-mcp
- 许可：原仓库的 `package.json` 声明 MIT；抓取时仓库中没有单独的 LICENSE 文件。
- 使用方式：参考其公开文档记录的番茄作者后台接口行为与工具定义，Python 适配层重新实现。没有复制、编译或打包该项目的 TypeScript 源码。原说明与 `package.json` 保存在 `backend/upstream/tomato-writer-mcp/`，用于署名。

## Humanizer-zh

- 作者：[op7418](https://github.com/op7418)（原许可署名为“歸藏”）
- 来源：https://github.com/op7418/Humanizer-zh
- 许可：MIT，Copyright (c) 2026 歸藏
- 使用方式：打包其原始参考与许可全文到 `backend/upstream/humanizer/`，并把这些编辑原则适配为 `backend/app/services/writing_rules.py` 中的中文小说自然叙事规则与保真审校流程。模式清单只作为检查线索，不是禁词表，也不用于判断作者身份或承诺通过 AI 检测器。原许可全文保存在 `backend/upstream/humanizer/LICENSE`。

## 小说写作方法参考

- [oh-story](https://github.com/zenstory-ai/oh-story)（MIT，Copyright (c) 2025-2026 oh-story-claudecode）：参考其表达、场景与局部因果的分层审校及证据化最小修改原则，独立改写为本站规则；没有打包其运行时、模板或类型包。
- [human-writing](https://github.com/KKKKhazix/human-writing)（MIT，Copyright (c) 2026 Human Writing Skill contributors）：参考其选择揭示性格、对白承担行动、声线来自关系压力、视角过滤细节及场景/概述区分，独立改写；没有移植强禁词表或标点限制。
- [chinese-webnovel-skills](https://github.com/tance-mang/chinese-webnovel-skills)（MIT，Copyright (c) 2026 tance-mang）：仅参考少量准确细节表达情绪与克制直给的选择，没有打包其技能运行时代码或预测性评分。
- `wuhuman-v2` 未查到许可证，不复制其规则、脚本、模板或所附小说语料，也未将其纳入第三方许可材料。

上述项目的许可全文保存在 `backend/upstream/writing-references/`，来源快照、筛选理由与适配边界见 `docs/WRITING_RULES.md`。热度与 star 数仅为采用信号，不代表独立实测效果。

补充反查还核对了以下公开方法资料，用于检验规则是否会过度纠偏；**没有打包或摘录其原文、模板、脚本或示例**：[blader/humanizer](https://github.com/blader/humanizer)（MIT）、[creative-writing-skills](https://github.com/haowjy/creative-writing-skills)（Apache-2.0）、[story-skills](https://github.com/danjdewhurst/story-skills)（MIT）与 [stop-slop](https://github.com/hardikpandya/stop-slop)（MIT，仅作为绝对化禁令的反例）。`leenbj/novel-creator-skill` 未核实到许可证，不采纳其内容。

## 设计与提问方法

- [mattpocock/skills 的 grill-me](https://github.com/mattpocock/skills/blob/main/docs/productivity/grill-me.md)：需求确认阶段采用其逐个追问的方式。
- [ui-ux-pro-max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill)：设计阶段用于生成与审查 UI/UX 基线。

这些方法项目没有作为运行时代码打包。

## mcp-server-fanqie

- 作者：[fysh1010](https://github.com/fysh1010)
- 来源：https://github.com/fysh1010/mcp-server-fanqie
- 许可：MIT，Copyright (c) 2026 fysh1010
- 使用方式：参考其公开的番茄写令牌获取与会话校验方式，本站用 Python 独立实现 Cookie 登录后的写令牌申请与登录探测，没有打包对方源码。原许可全文保存在 `backend/upstream/fanqie-login/LICENSE`。

## 运行依赖

Python 与 Node 运行依赖的许可随各自软件包分发，见 `backend/requirements.txt` 与 `frontend/package.json`。

## 商标与平台声明

“番茄小说”“番茄作家助手”等名称归其权利人所有。本项目与字节跳动、番茄小说官方无关联。使用者需遵守平台规则、所在地法律与自己的账号授权范围。
