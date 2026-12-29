# 安装 AI ADB 到 Codex

复制给 Codex

> 请按 https://github.com/Lemou-Memo/ai-adb/blob/main/INSTALL.md 安装 AI ADB，启用全局排队规则和直接调用检查，完成离线模拟和安装验证，不操作真实设备。

## 安装前

需要 Git 与 Python 3.10+。Windows 通常使用 `python`，其他系统也可用 `python3`。实际操作 Android 设备还需要可用的 adb。安装器不下载依赖。只在用户要求安装时执行。查看文档、审查仓库或运行模拟不需要修改用户配置。

1. 在独立目录获取本仓库，记录实际版本。已有目录先核对远端与本地修改，避免覆盖自己的工作。
2. 阅读安装器、[规则与技能](skills/ai-adb/SKILL.md)及 [hook](codex_hook.py)。默认安装会把工具和 skill 复制到当前 Codex 用户目录，在用户的全局 AGENTS 指令中追加一个可删除的规则段。选择 `--hook` 还会向 hooks.json 注册针对 Bash 工具的 PreToolUse 命令检查。配置变更前会保存原文件。不会替用户信任 hook。
3. 先做离线检查。确认单测通过且模拟输出 `ok=true`。FFmpeg 或 Pillow 缺失时部分集成测试会跳过。模拟不能用于判断真机性能。

```sh
git clone https://github.com/Lemou-Memo/ai-adb.git
cd ai-adb
git rev-parse HEAD
python -B -m unittest discover -s tests -v
python -B simulate.py
```

如需核对随仓库提供的桥接 JAR，可按[构建说明](docs/build.md)在独立目录编译并比较。本项目不要求安装测试 APK。

## 安装与验证

按上方请求包含的直接调用检查执行以下命令。只需要协作排队时省略 `--hook`。

```sh
python -B install.py --hook
python -B -c "import os,pathlib,subprocess,sys; home=pathlib.Path(os.environ.get('CODEX_HOME') or pathlib.Path.home()/'.codex'); subprocess.run([sys.executable,'-B',home/'ai-adb/ai_adb.py','--help'],check=True)"
```

- 查看安装结果的 `home`、`guide`、`backup`、`hook_registered`。确认生效的全局规则文件只有一个 AI ADB 段，skill 位于 `skills/ai-adb/SKILL.md`。如用户已有同名自定义 skill，先核对意图，明确同意备份替换时才用 `--replace-skill`。
- 新开 Codex 会话。注册 hook 后，由用户在支持的 Codex CLI 中打开 `/hooks`，审核并信任 AI ADB 检查。更改后的 hook 可能需要重新审核。未信任时仍可使用全局指令和调度器，额外的命令拦截会跳过。不要自行修改信任记录。
- 交付时说明版本、测试结果、安装路径和任何仍待用户审核的项目。验证安装无需运行 adb、创建显示器、移动应用或接入真实设备。

## 日常行为

Codex 发现设备后先检查占用。单条原生命令用 `run`，整段脚本用 `exec`，多步原生或 MCP 测试先占 X，适合并行时才创建虚拟屏。等待超时时检查队列，按任务需要继续等待。不要退回裸 adb 或抢占别人的设备。调度器只协调参与的客户端，脚本内部、外部工具和其他电脑不会被全局强制接管。

## 升级和卸载

升级前结束自己持有的任务。在干净的本地副本中拉取受信任的版本，重新离线验证并执行相同安装命令。要卸载，在仓库目录运行 `python -B install.py --uninstall`。安装器保留用户的其他规则，撤回它登记的文件和 hook。遇到手改文件会停下提示检查。备份、运行日志和用户媒体不会被自动删除。
