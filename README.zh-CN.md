# gemini-folderbus (`fbus`)

**[🇺🇸 English README](./README.md)** | **🇨🇳 简体中文** | **[MIT License](./LICENSE)**

**告别每分钟点十次“允许”确认卡——1 分钟把你的 macOS 桌面版 Gemini 变成全自动 Code Agent。**

## 它到底解决什么痛点？

macOS 版 Gemini 明明已经能改你电脑里的代码文件了，为什么真拿它写项目还是很难受？

- **装包跑测试疯狂弹窗**：每次 `npm install`、`pytest`、`git push` 都得停下来等你手点确认，根本没法“改代码 → 跑测试 → 看报错自动修到全绿”；
- **前后端服务挂不住**：`npm run dev` 对话一停就死，想开 `tmux` 直接报权限拒绝；
- **看不见你本机登好的账号**：你终端明明早就登好了 `gh`（GitHub）和 `colab`（云端显卡），它在隔离环境里却完全读不到登录态；
- **点不了你的真 Chrome，多任务同时改代码还会互踩文件**。

**`gemini-folderbus` 用 1 分钟把这些限制全打通**：不改动客户端程序、不装任何 Python 第三方依赖包、也不开放危险的任意 Shell，就能让 Gemini **全程 0 弹窗** 跑通开发全流程。

## 1 分钟无脑安装（总共就 3 步）

### 第 1 步：在 Mac 终端运行安装脚本

将本仓库克隆到 `~/agent-tools/gemini-folderbus` 目录后，在终端执行：

```text
cd ~/agent-tools/gemini-folderbus
./install.sh
```

*（零配置：脚本会自动识别你电脑上的 `~/Desktop`、`~/Documents`、`~/Projects` 等代码目录写入安全白名单，并注册开机后台自启。）*

### 第 2 步：在 Gemini 里连上文件夹 + 导入技能

1. 打开 macOS Gemini 聊天框左下角 **`+` 号 → 连接文件夹（Connect Folder）**，勾选你的用户主目录（或同时勾选 `~/agent-tools` 与你的项目目录）。
2. 打开 Gemini 的 **Skills（技能）** 管理页，把仓库里的 [`skills/folderbus-harness/SKILL.md`](./skills/folderbus-harness/SKILL.md) 传上去 *（只需导一次，以后新开任何对话它都自动懂怎么用 `fbus`，不用你重复教）*。

### 第 3 步：发第一句话验证握手

在 Gemini 聊天框里直接发这一句：

```text
用本地离线命令跑一下 ~/.local/bin/fbus ping，确认一下免弹窗通道通没通。
```

看到它回复你 `"status": "alive", "network_ok": true`（且全程没有弹任何确认框），**就大功告成了！**
*（如果你连第 2 步的 Skill 都懒得导，直接在聊天里跟它说一句：“以后跑装包、单测、git/gh 和常驻服务，统一用离线命令调 `~/.local/bin/fbus`”也一样能用。）*

## 装好之后怎么跟 Gemini 说话？（直接抄这 4 种用法）

装完之后**你平时完全不用自己背任何命令**，直接在 Gemini 聊天框里用大白话吩咐它干活就行：

- **用法 1：全自动跑单测修 Bug（0 弹窗闭环）**
  > “帮我给 `~/Desktop/my-app` 装上 `zod`，跑一遍单元测试；如果有报错你自己看日志改代码重跑，直到全部通过再汇报。”
- **用法 2：后台常驻跑前后端服务 + 查报错**
  > “在后台把 `my-app` 的前端服务启动起来，看下日志告诉我跑在哪个端口上。”
  > *（你想自己看后台实时终端画面？随时在自己终端敲 `~/.local/bin/fbus attach` 就能切进去看，按 `Ctrl+B` 松开再按 `D` 退出。）*
- **用法 3：直接用你本机登录态提 GitHub PR / 跑 Colab 显卡**
  > “新建一个 `feat/login` 分支把刚改的代码提交推上去，用我本机的 `gh` 直接建个 PR。”
  > “用我本机的 `colab` 把 `eval.py` 丢到云端 T4 GPU 上跑完，把结果拉回来并记得关停实例。”
- **用法 4：拆多个子任务同时改代码不冲突**
  > “建两个独立的 worktree 目录，派两个子任务同时重构用户模块和订单模块，各自跑通类型检查后把两份 diff 发我看。”

## 可选进阶增强（想用哪个装哪个）

1. **让 Gemini 直接操作你已登录的真 Chrome 浏览器**：
   在 Chrome 安装并开启 [Agent360 Browser MCP](https://github.com/Agent360dk/browser-mcp) 扩展，再把仓库里的 [`skills/agent360-browser/SKILL.md`](./skills/agent360-browser/SKILL.md) 传进 Gemini 的 **Skills** 页。之后就能直接说：
   > “在后台用我的 Chrome 打开刚才启动的本地网页，点一下登录按钮看控制台有没有报错，测完把标签关掉，不要抢我当前窗口焦点。”
2. **补齐 `tmux` 与编译器级静态检查工具（推荐）**：
   用 Homebrew 装好 `tmux` 与 `ripgrep`，再用 npm 全局装好 `@ast-grep/cli`、`pyright`、`typescript`，Gemini 就能用 1 步指令秒查全仓函数定义并抓出所有类型错误。

## 安全吗？会不会误删我电脑文件？

不同于市面上直接给 AI 裸开任意终端权限的插件，`gemini-folderbus` 在 [`allowlist.json`](./config/allowlist.example.json) 里默认锁死了安全护栏：
- **只准在白名单目录干活**：越出项目目录自动拒单，双向拦截 `.ssh`、`.aws`、`Keychains`、`secrets` 等敏感路径；
- **防命令拼接**：强制按参数数组执行（`shell=False`），`&&`、`;`、反引号拼接全部无效；
- **拦截高危动作**：默认禁止 `-c` / `-e` 内联执行、禁止强制覆盖远端分支、禁止直接 `npm publish`；
- **随时一键卸载**：在仓库目录运行 `./uninstall.sh` 即可停止后台服务并清理干净。

<details>
<summary><b>底层原理与人类手动命令速查（点击展开）</b></summary>

### 一句话原理

客户端限制了内置终端联网，但读写你授权的本地文件夹是免弹窗的。Gemini 把要执行的任务写成 JSON 丢进 `inbox/` 文件夹 → 你电脑后台的 `launchd` 服务校验白名单后在真实用户环境里执行，并把输出写回 `outbox/` 和 `logs/` → Gemini 直接读文件拿回结果。

### 你自己在终端可用的管理命令

```bash
~/.local/bin/fbus ping          # 检查后台服务、tmux 与外网状态
~/.local/bin/fbus doctor        # 检查本机已识别的开发工具路径
~/.local/bin/fbus status        # 查看正在后台运行的开发服务
~/.local/bin/fbus attach        # 进入后台 tmux 房间盯屏 (Ctrl+B 松开按 D 退出)
~/.local/bin/fbus worktree list # 查看当前并发子任务的隔离目录
./uninstall.sh                  # 一键停止并卸载服务
```

</details>

## 开源协议与声明

基于 [MIT License](./LICENSE) 开源。*本项目为非官方社区开源工具，与 Google LLC 无隶属、维护或背书关系。*
