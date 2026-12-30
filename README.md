# AI ADB

[![CI](https://github.com/Lemou-Memo/ai-adb/actions/workflows/ci.yml/badge.svg)](https://github.com/Lemou-Memo/ai-adb/actions/workflows/ci.yml) [![License MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**AI ADB 帮多个 Codex 会话和自动化脚本共用一台 Android 真机，减少抢前台、点错页面和截错屏的问题。**

[交给 Codex 安装](INSTALL.md) · [English](docs/english.md) · [源码构建](docs/build.md) · [离线模拟](#离线验证)

## 它解决什么问题？

假设你开了两个 Codex 窗口，共用一台通过 ADB 连接的平板。窗口 A 正在测试 Wi-Fi 密码输入框，窗口 B 突然打开了视频应用。A 仍按上一张截图里的坐标点击“连接”，这次点击就可能落在视频上。事后看录屏，也很难判断是哪次操作改变了页面。

AI ADB 在任务开始前检查设备占用，省去你手动协调多个窗口的麻烦。

- **都要用主屏时，按顺序测试。** A 可以从打开设置到验证结果一直独占真机。B 自动排队，等 A 释放后再启动应用。
- **不同应用支持副屏时，可以并行测试。** A 和 B 各用一块虚拟屏，分别截图和录屏。发送手势前，工具会核对屏幕和前台应用，发现不匹配就停止发送。

只有通过同一调度器发起的任务才会互相等待。手动触屏、其他电脑和直接调用 adb 的外部程序仍可能干扰测试。

## 一句话安装

把下面这句话发给 Codex。

> 请按 https://github.com/Lemou-Memo/ai-adb/blob/main/INSTALL.md 安装 AI ADB，启用全局排队规则和直接调用检查，跑离线验证。不要操作真实设备。

安装器保留已有的全局指令，在 Codex 用户目录中加入调度工具、skill 和一段有标记的规则。选择 `--hook` 会注册额外的直接调用检查。安装后新开会话，在支持的 Codex CLI 中用 `/hooks` 检查并信任该项。安装器不修改信任记录、系统 PATH 或原有 adb。

## 两种使用方式

| 任务 | 如何调度 |
| --- | --- |
| 单条 ADB 命令 | `run` 自动等待整机，透传标准输入输出和退出码，结束后释放 |
| Python 自动化脚本 | `exec` 在脚本运行期间持有整机，传入 ANDROID_SERIAL |
| 多步测试、设备 MCP、主屏手势、性能分析 | 先取得 X 独占，任务所有者可复用 X，恢复现场后关闭 |
| 两个不同应用同时测试 | `auto open` 各分配一块虚拟屏，定向截图、触控及独立无声录像 |

如果另一个会话正在验证键盘，普通 `run` 就会等待它释放 X。等待期间，当前持有人仍能操作和清理。新申请按入队次序处理，默认等 120 秒。超时会报错，不会抢屏或退回主屏。设备枚举、身份核对和查看状态无需排队。

## 命令行示例

需要 Python 3.10+ 和可用的 Android Platform Tools。录制 MP4 时还需要带 libx264 的 FFmpeg。以下示例在仓库根目录运行，替换 SERIAL 和示例包名。Codex 自动使用会话标识，普通终端请为每个独立任务指定唯一的 `--owner`。

```sh
python ai_adb.py devices
python ai_adb.py -s SERIAL status
python ai_adb.py -s SERIAL run -- shell wm size
python ai_adb.py -s SERIAL exec --wait 300 -- python test.py
```

多步操作需要从第一步到恢复完成一直占用设备。把关闭操作放进自动化程序的 finally。

```sh
python ai_adb.py -s SERIAL --owner test1 X open
python ai_adb.py -s SERIAL --owner test1 run -- shell getprop ro.build.version.sdk
python ai_adb.py -s SERIAL --owner test1 X keep
python ai_adb.py -s SERIAL --owner test1 X close
```

### 并行虚拟屏

```sh
python ai_adb.py -s SERIAL --owner task1 auto open org.example.first --size 1280x800/240
python ai_adb.py -s SERIAL --owner task2 auto open org.example.second
python ai_adb.py -s SERIAL --owner task1 status
```

按每次返回的 `slot` 操作，显示器 ID 每次分配都可能变化。下例假设 task1 获得 A。先看截图确认落点，输出文件不能重名。

```sh
python ai_adb.py -s SERIAL --owner task1 A screenshot before.png
python ai_adb.py -s SERIAL --owner task1 A record clip.mp4 --seconds 30 --fps 8
python ai_adb.py -s SERIAL --owner task1 A tap 400 300
python ai_adb.py -s SERIAL --owner task1 A swipe 600 600 600 200 --ms 300
python ai_adb.py -s SERIAL --owner task1 A screenshot after.png
python ai_adb.py -s SERIAL --owner task1 A stop-record
python ai_adb.py -s SERIAL --owner task1 A close
```

task2 完成后也要用自己的 owner 和实际槽位执行 close。另有 `back`、`launch`、`keep`。默认空闲 1200 秒释放，关闭会销毁该屏活动。工具按需取图，未录制且无截图请求时不传图。录像为 1–15 fps，缺帧可重复上一帧。不要从录像帧率推断应用性能。

## 资源与并发

```sh
python ai_adb.py -s SERIAL monitor
python ai_adb.py -s SERIAL --owner admin configure --max-slots 4 --cpu-limit 85 --gpu-limit 90 --min-memory 768 --thermal-limit 3
```

- 每台设备默认最多 4 路，空闲时可设 1–6 路。设置保存在当前系统用户的本机状态目录。容量是软件上限，建议从两路开始验证。
- 新共享请求在队首时采样。CPU 达 85%、GPU 达 90%、可用内存低于 768 MiB、系统热状态达到 3，任一命中就等待并重试。以上是可调的初始策略。不会强退已有任务。温度和 GPU 数据依赖设备开放程度，缺失返回 null。缺少内存或同时缺少 CPU 与热状态时，最多允许两路。
- `--wait 0` 立即尝试，冲突时返回失败。新申请严格按 FIFO 处理，等待某一指定槽的任务也会挡住后续申请。持有者的操作可继续。性能测试可用 `auto open --profile performance` 预留 X，再调用 `run`。
- 本地日志 `load.jsonl` 记录开屏、负载等待、监测和主动释放等事件。状态根目录为 Windows 的 `%LOCALAPPDATA%/ai-adb/v1`，其他系统为 `~/ai-adb/v1`，每台设备按身份摘要区分。状态文件可能含序列号、包名和录制路径，提交问题前请脱敏。

## 边界

- 协调范围是同一台电脑、同一操作系统用户、使用同一调度器的任务。硬件触控、其他电脑、未接入的脚本或 MCP 仍可能干扰。owner 用于协作，不能隔离恶意用户。无法读取硬件序列号时只按传输序列号协调，不要同时用 USB 与 Wi-Fi 访问同一设备。
- `exec` 要求脚本同步运行、遵守 ANDROID_SERIAL，不能自行选择其他设备。不要让后台任务在脚本退出后继续操控设备。包装进程被强杀后，先核实子进程已停止。整机锁不覆盖 ADB 服务级重启或跨设备操作。
- 每块屏使用独立的 Android VirtualDisplay 和 ImageReader。通过普通 ADB shell 启动本项目的临时 JAR，不安装常驻 APK。依赖系统内部接口及厂商策略。只在兼容设备上使用，不能保证所有 Android 版本、单实例应用、输入法、权限弹窗或受保护画面均可用。
- 画面可并行采集，手势在设备锁内依次提交。共享硬件、账号和部分焦点。启动前检查其他屏的同包任务，仅在允许移动已有后台任务时才传 `--allow-background-task`。目标应用自行启动其他任务时仍可能改变主屏。设备状态不符时停下检查。
- 安装器只改本机 Codex 配置。[全局规则](https://developers.openai.com/codex/guides/agents-md/)用于安排操作。[可选 hook](https://developers.openai.com/codex/hooks/) 检查常见直接 shell 调用，不能解析所有脚本、别名和嵌套解释器。实际占用检查与排队由工具执行。

## 离线验证

```sh
python -B -m unittest discover -s tests -v
python -B simulate.py
```

模拟器在临时目录启动真实的调度进程和客户端。1、2、3、4、6 路共 16 个会话，检查 32 条定向输入、16 个带屏号的合成 PNG、7 类拒绝及 FIFO。不会连接真机。模拟结果用于验证调度与路由，不能衡量真实设备性能。可选录像集成测试使用 Pillow、FFmpeg 与 ffprobe。

[MIT](LICENSE) · [English guide](docs/english.md)
