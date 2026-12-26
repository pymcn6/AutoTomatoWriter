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

## 设计与提问方法

- [Humanizer-zh](https://github.com/op7418/Humanizer-zh)：界面文案与文档按其中文写作规范整理。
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
