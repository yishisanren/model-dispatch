# model-dispatch：按任务难度和模型能力分工

让 AI 编程助手当主管：难活交给强模型，常规活交给性价比高的模型，写的人不验自己，没做成按原因处理。

## 安装

用 git（以后 `git pull` 就能更新）：

```sh
git clone https://github.com/yishisanren/model-dispatch.git ~/.agents/skills/model-dispatch
```

Claude Code 把目标路径换成 `~/.claude/skills/model-dispatch`。

用压缩包：解压后把 `model-dispatch` 整个文件夹放到：

| 工具 | 位置 |
|---|---|
| Claude Code | `~/.claude/skills/` |
| Codex | `~/.agents/skills/` |
| DeepSeek Harness（dsh） | `~/.agents/skills/`（和 Codex 共用，装一次两边都能用） |
| 其他读取 `~/.agents/skills/` 的工具 | `~/.agents/skills/` |

拿不准自己是哪种工具就放 `~/.agents/skills/`。让 AI 帮你装时，它需要写这个目录的权限，弹出审批请同意。

新开一个会话生效。

## 使用

说「用 model-dispatch 分工做这件事」，或直接说「帮我分工，派 agent 做」。说「复盘一下分工」会根据积累的记录给调整建议。

## 第一次用

不用手工配置。它会先检测你机器上能用的模型：

1. 读当前工具（Codex 或 DeepSeek Harness）里配置的模型和通道（不耗额度）。
2. 挑打算用的型号各实际调用一两次，确认能用、能不能看图（耗少量额度或费用）。
3. 生成花名册 `~/.model-dispatch/roster.md`，给你看分档结果。分得不对直接说，或自己改文件。

换了模型说一句「重新检测一下模型」；超过 14 天也会自动重测。

需要 Python 3.8 以上。第三方通道的数据边界请按公司规定填进花名册。手上只有一家模型时，支付、安全、数据丢失这类高风险改动需要人看过 diff 才算完成。
