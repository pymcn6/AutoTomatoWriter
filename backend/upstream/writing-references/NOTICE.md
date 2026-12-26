# 写作方法研究来源与改编说明

本目录只保存参考项目所附 MIT 许可文本，不打包其整仓提示词、脚本、模板或示例语料。
AutoTomatoWriter 把下列公开项目的**方法原则**独立改写为 `backend/app/services/writing_rules.py`、
规划字段和定稿审校提示，不表示原作者为本站或生成效果背书。

- `oh-story`：<https://github.com/zenstory-ai/oh-story>（`zenstory-ai/oh-story`）。借鉴“表达 → 场景 → 局部因果”的分层检查、仅做有证据的最小修改、保留必要心理与有意节奏。只取方法与判据，不引入整套 Agent 运行时或全部类型包。许可见 `oh-story/LICENSE`。
- `human-writing`：<https://github.com/KKKKhazix/human-writing>（`KKKKhazix/human-writing`）。借鉴“性格藏在选择里”“对白在做事”、声线来自身份关系与压力、细节跟着视角、区分场景与概述。未采用其全量禁用标点/词表，也未把通用散文限制强加给类型小说。许可见 `human-writing/LICENSE`。
- `chinese-webnovel-skills`：<https://github.com/tance-mang/chinese-webnovel-skills>（`tance-mang/chinese-webnovel-skills`）。仅选择性借鉴用少量准确细节表达情绪、关键处保留人物选择的非平均性；不采用其全部规则、统计预测或默认第一人称写法。许可见 `tance-mang/LICENSE`。

`wuhuman-v2` 经调查未发现许可证，因此不复制其规则、模板、脚本或小说语料，也不作为本站规则的文本来源；其中“对白承受人物压力”的问题意识已由上述 MIT 项目互证并由本站独立表述。

补充反查核对过 `blader/humanizer`（英文 MIT）、`haowjy/creative-writing-skills`（英文 Apache-2.0）、`danjdewhurst/story-skills`（MIT）及 `hardikpandya/stop-slop`（MIT，仅取反例边界）的公开方法说明。它们只用于检查规则是否过度纠偏：例如直接写情绪并非缺陷、不把情绪词统一替换为通用生理动作、统计只能定位不能裁判；本目录未打包或摘录这些项目的原文、脚本、模板或示例。`leenbj/novel-creator-skill` 未核实到明确许可，不采纳。

热度、许可证与版本为 2026-12-26 的调查快照，不是质量对照实验结果，详见 `docs/WRITING_RULES.md`。
