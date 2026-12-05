# gemini-folderbus (`fbus`)

**[English README](./README.md)** | **简体中文** | **[MIT License](./LICENSE)**

**基于“文件夹即异步总线（Filesystem-as-IPC）”的本地工程协作底座：通过受白名单约束的宿主机服务，为 macOS Gemini Desktop 及其他桌面 AI 助手提供顺畅的自动化 TDD、`tmux` 常驻服务托管、并发 `Git Worktree` 隔离、AST/LSP 静态诊断与浏览器自动化能力。**

## 背景与原理

macOS 桌面端 AI 助手默认在隔离环境中运行内置终端：运行 `npm`、`uv`、`pytest` 等联网操作需逐次点击确认卡，无法创建本地 `tmux` 持久化会话，隔离 `$HOME` 也无法直接复用本机已登录的 `gh` 与 `colab` 工具链。

`gemini-folderbus` 采用 **Python 3.10+ 纯标准库（零第三方依赖）** 实现了一套宿主机 `launchd` 用户服务，通过监听工作区内的 `inbox/` 与 `outbox/` JSON 任务队列，在严格校验目录与命令白名单的前提下完成工程闭环。

## 核心能力对比

| 工程维度 | 默认桌面端体验 | 接入 `gemini-folderbus` (`fbus`) 后 |
| :--- | :--- | :--- |
| **TDD 单测与包管理** | 联网操作需逐次人工点击确认卡 | 在 `allowed_roots` 与白名单命令内自动闭环 |
| **本机 `gh` 与 `colab`** | 隔离 `$HOME` 读不到本机登录态 | 直接复用宿主机登录态查/建 PR、调度 Colab 云端 GPU |
| **常驻服务托管 (`tmux`)** | 无法跨轮次保活热更新开发服务 | 独立 `tmux` 会话保活、就绪正则探针、5MB 自动轮转去色日志、支持人工 `fbus attach` |
| **多子任务并发隔离** | 多个子对话共享同一目录易互相覆盖 | `fbus worktree` 秒级切独立分支目录，自动零拷贝软链 `node_modules` / `.venv` |
| **AST 导航与静态体检** | 多轮正则搜索与整文件读取，消耗单轮步数 | `fbus intel` 单步完成骨架提取、定义跳转、分类查引用、`ast-grep` 搜索与 `tsc` + `pyright` + `ruff` 体检 |
| **真 Chrome 浏览器协同** | 仅支持无状态浏览器或逐步确认 | 常驻 `@agent360/browser-mcp` 桥接器（热延迟 `2ms`），在独立颜色标签组内无感操作 |

## 安全边界设计

- **纯 `argv` 参数数组执行（`shell=False`）**：直接按参数数组启动子进程，不经过 Shell 字符串拼接解释；
- **目录与敏感路径白名单**：强制校验 `cwd` 位于 `allowed_roots` 内，并对敏感目录片段进行双向拦截；
- **高风险参数防护**：默认禁用 `-c` / `-e` / `--eval` 内联代码参数以及强制推送、直接发包等子命令；
- **环境变量净化**：仅向子进程传递安全 `PATH` 与代理变量；
- **脏工作区防丢保护**：`fbus worktree cleanup` 遇到未提交代码时默认拒绝清理，并在移除前先解绑依赖软链，确保主仓库依赖完好无损。

## 快速上手（macOS）

1. 将本仓库放置在已授权给桌面客户端的工作区目录下，并在终端运行一次安装脚本：

```text
cd gemini-folderbus
./install.sh
```

2. 编辑自动生成的 `allowlist.json`，将你的代码存放总目录填入 `allowed_roots`（每次任务动态读取，无需重启服务）。

3. 可选推荐增强工具：
   - Homebrew 安装 `tmux` 与 `ripgrep` (`rg`)
   - npm 全局安装 `@ast-grep/cli` (`sg`)、`pyright`、`typescript` (`tsc`)
   - `uv` 安装 `ruff`

4. 将 [`skills/folderbus-harness/SKILL.md`](./skills/folderbus-harness/SKILL.md)（如配合 Chrome 扩展 [Agent360 Browser MCP](https://github.com/Agent360dk/browser-mcp) 使用，可一并导入 [`skills/agent360-browser/SKILL.md`](./skills/agent360-browser/SKILL.md)）添加到桌面客户端的 Skills 管理界面中。

## 常用 `fbus` 命令参考

```bash
fbus ping                                                        # 检查守护服务心跳、tmux 与网络状态
fbus doctor                                                      # 查看本机开发工具链探测路径
fbus run --cwd ~/Projects/my-app -- pnpm test                    # 运行单测或安装依赖
fbus start web --cwd ~/Projects/my-app --ready "Local:" -- pnpm run dev
fbus attach web                                                  # 人工切进后台 tmux 房间盯屏 (Ctrl+B 松开按 D 退出)
fbus worktree create --repo ~/Projects/my-app --task feat-login  # 创建多子任务并发隔离 Worktree
fbus intel outline ~/Projects/my-app/src                         # 毫秒级提取全仓符号大纲
fbus intel defs AuthService --cwd ~/Projects/my-app              # 精准跳转到定义
fbus intel refs AuthService --cwd ~/Projects/my-app              # 按定义/导入/调用三栏分类查找全仓引用
fbus intel diagnostics --cwd ~/Projects/my-app                   # 一键串联 tsc + pyright + ruff 静态诊断
```

## 测试与卸载

- 运行离线自动化测试套件：`python3 -m unittest discover -s tests -p "test_*.py" -v`
- 停止并卸载开机自启服务：`./uninstall.sh`

## 开源协议与非官方声明

基于 [MIT License](./LICENSE) 开源。

*本项目为非官方社区开源工具，与 Google LLC 无隶属、维护或背书关系（Unofficial community project; not affiliated with or endorsed by Google LLC）。*
