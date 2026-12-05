# gemini-folderbus (`fbus`)

**[🇺🇸 English README](./README.md)** | **🇨🇳 简体中文** | **[MIT License](./LICENSE)**

**告别每分钟点十次“允许”确认卡——1 分钟把你的 macOS 桌面版 Gemini 变成零弹窗、全自动的满血 Code Agent。**

## 它到底解决什么痛点？

macOS 版 Gemini 明明已经能改你电脑里的代码文件了，为什么真拿它写项目还是处处受限？

- **装包跑容器疯狂弹窗**：每次 `npm install`、`docker compose up`、`pytest`、`git push` 都得停下来等你手点确认，根本没法“改代码 → 跑测试 → 看报错自动修到全绿”；
- **非登录 Shell 的 `PATH` 盲区**：客户端内置沙盒读不到你的 `~/.zshrc`、`/opt/homebrew/bin` 与 `/Applications/Docker.app`，你电脑明明装了 Docker 或新装了 CLI 工具，它却误判“未安装”；
- **前后端服务挂不住**：`npm run dev` 对话一停就死，想开 `tmux` 直接报权限拒绝；
- **看不见你本机登好的账号**：你终端明明早就登好了 `gh`（GitHub）和 `colab`（云端显卡），它在隔离环境里却完全读不到登录态；
- **点不了你的真 Chrome，多窗口改不同分支还会污染主工作区**。

**`gemini-folderbus` v2.0 用 1 分钟一劳永逸打通所有阻塞**：采用 **默认全放行（Permissive）+ 高危黑名单熔断 + 动态登录 `PATH` 自刷新** 架构，零 Python 第三方依赖、禁止拼接危险 Shell 字符串，新装任何软件无需改配置、无需重启守护进程即可 **0 秒免弹窗生效**。

## 1 分钟无脑安装（不用手改配置、不用手动传文件）

### 第 1 步：在 Mac 终端运行安装脚本

将本仓库克隆到 `~/agent-tools/gemini-folderbus` 目录后，在终端执行：

```text
cd ~/agent-tools/gemini-folderbus
./install.sh
```

*（零配置：脚本会自动把你电脑上的 `~/Desktop`、`~/Documents`、`~/Projects` 等目录加入工作区范围，自动提取 `/bin/zsh -lic` 真实登录 `PATH`，并注册开机后台自启。）*

### 第 2 步：在 Gemini 里连上文件夹

点击 macOS Gemini 聊天输入框左下角的 **`+` 号 → 连接文件夹（Connect Folder）**，勾选你的用户主目录（或同时勾选 `~/agent-tools` 与你的项目目录）。

### 第 3 步：复制这一句话发给 Gemini（它会自动把技能装进自己脑子里！）

连设置界面都不用找、文件也不用手动上传——直接在聊天框发下面这一句，**Gemini 会自己读取本地 `SKILL.md` 完成技能安装，并当场验证免弹窗通道**：

```text
请从 ~/agent-tools/gemini-folderbus/skills/folderbus-harness/SKILL.md 帮我导入安装技能，然后用离线命令跑一次 ~/.local/bin/fbus ping 验证连通性。
```

看到界面弹出技能已保存卡片，并且回复你 `"status": "alive", "security_mode": "permissive"`（全程无任何联网弹窗），**就彻底装完了！以后新装任何 CLI 工具（如 `brew install`、`docker`、`uv`、`bun`）都会自动识别、0 秒生效。**

## 装好之后怎么跟 Gemini 说话？（直接抄这 4 种大白话）

装完之后**你平时完全不用自己背任何命令**，直接在 Gemini 聊天框里像吩咐真工程师一样说人话：

- **用法 1：调 Docker 容器 + 全自动跑单测修 Bug（0 弹窗闭环）**
  > “帮我用 `docker compose` 把 `~/Desktop/my-app` 的数据库跑起来，装好依赖跑一遍集成测试；有报错你自己看日志改代码重跑，直到全绿再汇报。”
- **用法 2：后台常驻跑前后端服务 + 查报错**
  > “在后台把 `my-app` 的前端服务启动起来，看下日志告诉我跑在哪个端口上。”
  > *（你想自己看后台实时终端画面？随时在自己终端敲 `~/.local/bin/fbus attach` 就能切进去看，按 `Ctrl+B` 松开再按 `D` 退出。）*
- **用法 3：直接用你本机登录态提 GitHub PR / 跑 Colab 显卡**
  > “新建一个 `feat/login` 分支把刚改的代码提交推上去，用我本机的 `gh` 直接建个 PR。”
  > “用我本机的 `colab` 把 `eval.py` 丢到云端 T4 GPU 上跑完，把结果拉回来并记得关停实例。”
- **用法 4：零拷贝切独立 Worktree 试新方案，不弄脏主目录**
  > “给 `my-app` 切一个独立的 worktree 目录重构登录模块（别动我主目录正在写的代码），跑通 `tsc/pyright` 静态检查后把 diff 发我审阅。”

> **避坑小贴士（主对话 vs. 异步子 Agent）**：macOS 桌面端连接的本地文件夹**仅对当前主对话窗口可见**，后台派生的异步子 Agent 运行在纯云端沙盒中，不会继承本地目录挂载。自带的 `folderbus-harness` 技能已内置此路由规则：所有本地读写与 `fbus` 任务（后台自带 6 线程并发池）统一由主对话直接执行，而云端子 Agent 专门负责网页调研、云盘检索或调用云端 MCP，两者互不锁死、各司其职。

## 安全吗？默认全放行会不会误删系统？

`gemini-folderbus` v2.0 在 [`allowlist.json`](./config/allowlist.example.json) 中提供 **默认全放行（`permissive`）/ 可选严格白名单（`allowlist`）双模式**，并在底层锁死四道硬核熔断护栏：

1. **目录边界与凭据隔离**：仅允许在 `allowed_roots` 项目目录内工作，自动拦截 `.ssh`、`.aws`、`.gnupg`、`Library/Keychains`、`secrets` 等敏感路径段；
2. **结构化参数数组执行（`shell=False`）**：天然免疫 `;`、`&&`、反引号命令注入，即便显式调用 `sh -c` 也会拆解子命令执行同等黑名单审计；
3. **高危黑名单硬熔断（始终强制生效）**：
   - **提权与系统级命令**：拦截 `sudo`、`su`、`csrutil`、`dscl`、`visudo`、`doas`、`pkexec`
   - **关机重启**：拦截 `shutdown`、`reboot`、`halt`、`poweroff`、`launchctl reboot/halt`
   - **钥匙串敏感导出**：拦截 `security dump-keychain`、`security export`、`security find-*-password -w/-g`
   - **毁灭性删盘与格式化**：拦截 `diskutil erase*`、`mkfs*`、`newfs*`、写入 `/dev/r?disk*` 的 `dd`，以及目标指向 `/`、`~`、`$HOME`、`/Users` 或用户主目录本身的 `rm`（**同时完整保留项目目录内正常的 `rm -rf node_modules / dist / build` 清理能力**）；
4. **可选严格白名单模式**：如果你希望仅允许指定二进制，只需将 `allowlist.json` 中的 `"security_mode"` 改为 `"allowlist"` 即可随时切回白名单模式。

## 可选进阶增强（同样一句话自动装好）

1. **让 Gemini 直接操作你已登录的真 Chrome 浏览器**：
   在 Chrome 安装并开启 [Agent360 Browser MCP](https://github.com/Agent360dk/browser-mcp) 扩展，然后直接对 Gemini 说一句：
   > “请从 `~/agent-tools/gemini-folderbus/skills/agent360-browser/SKILL.md` 帮我导入安装浏览器技能。”
2. **补齐 `tmux` 与编译器级静态检查工具（推荐）**：
   用 Homebrew 装好 `tmux` 与 `ripgrep`，再用 npm 全局装好 `@ast-grep/cli`、`pyright`、`typescript`，Gemini 就能用 1 步指令秒查全仓函数定义并抓出所有类型错误。

<details>
<summary><b>底层原理与人类手动命令速查（点击展开）</b></summary>

### 一句话原理

客户端限制了内置终端联网与登录 `PATH`，但读写你授权的本地文件夹是免弹窗的。Gemini 把任务写成 JSON 丢进 `inbox/` → 后台 `launchd` 服务自动同步你的 `/bin/zsh -lic` 真实 `PATH`（遇到新装工具 `command not found` 时还会自动重刷 `PATH` 重试一次），通过高危黑名单审计后在真实用户环境执行，并把结果写回 `outbox/` → Gemini 直接读文件拿回输出。

### 你自己在终端可用的管理命令

```bash
~/.local/bin/fbus ping                # 检查后台服务、安全模式、tmux 与外网状态
~/.local/bin/fbus env-check           # 查看当前生效的登录 PATH、黑名单规则与已识别工具
~/.local/bin/fbus env-check --refresh # 手动强制重刷 /bin/zsh -lic 登录 PATH
~/.local/bin/fbus reload              # 平滑热重启后台守护进程
~/.local/bin/fbus status              # 查看正在后台运行的开发服务
~/.local/bin/fbus attach              # 进入后台 tmux 房间盯屏 (Ctrl+B 松开按 D 退出)
~/.local/bin/fbus worktree list       # 查看当前活跃的隔离工作区目录
./uninstall.sh                        # 一键停止并卸载服务
```

</details>

## 开源协议与声明

基于 [MIT License](./LICENSE) 开源。*本项目为非官方社区开源工具，与 Google LLC 无隶属、维护或背书关系。*
