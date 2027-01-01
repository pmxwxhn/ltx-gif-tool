# LTX 动图帧截取小工具（LTX GIF Tool）

**当前版本：v1.1（2026-12-31 发布；2027-01-01 修复重传）**

从视频中自动挑选精彩帧并批量生成 GIF 的 Windows 桌面小工具：支持拖放/点选视频、高潮片段快速识别、候选缩略图墙勾选、手动时间点、并行压制、实时进度条与日志。

![主界面](docs/screenshot-main.png)

> ⚠️ 仅限 18 岁以上成年人使用。请遵守你所在地区的法律法规及目标站点的版规。

## 功能特性

- **拖放即用**：拖入或点选一个/多个视频文件，批量生成 GIF / 静态帧
- **三种选帧方式**（开关互斥）
  - **精彩特写（NudeNet 优先）**：全片并行抽帧打分，top 300 再跑 NudeNet 私密部位检测
  - **识别高潮片段（音频 + 动作）**：先只听音轨（0.1s 粒度响度/音高变化）1 秒网格打分 → 取间隔 ≥8 秒的 top 30 候选 → 只对候选段做 ±3 秒局部动作 + 画面特写评分（启发式评分，非语义级识别；2 小时片实测约 24 秒）
  - **都不勾**：全片均匀抽帧

  ![高潮片段识别实测耗时（约 24 秒，30 个候选）](docs/screenshot-climax-log.png)

- **候选缩略图墙（默认开）**：分析完弹出候选窗口（最多 40 个，按分数从高到低，带时间码/排名/高潮分/音频/动作），默认勾前 N 个；可全选/全不选/按分数选前 N/逐个勾选，**点缩略图或卡片文字也能选中/取消**；点「开始生成」才压制，点「取消」不生成

  ![候选缩略图墙实测（30 个候选，默认勾选前 12 个）](docs/screenshot-candidates.png)

- **手动时间点**：支持 `12:34`、`1:02:03`、`754.5`、区间 `15:20-15:26`（0.5~30 秒），手填后跳过分析直接生成
- **GIF 命中点居中**：命中点放在 GIF 前 40%（5 秒 GIF = 命中前 2 秒、后 3 秒）
- **参数实时生效**：分析中/预览窗口打开期间在主界面改「单张秒数」等参数，确认生成时按最新值执行
- **并行压制**：GIF 最多 4 并发、超 MB 自动降档（最多 5 档）；静态帧最多 6 并发；精彩特写全片抽帧也并行
- **输出可配**：默认 `<程序目录>\动图\<视频名>\1.gif...` 与 `<程序目录>\静态帧\<视频名>\fanartN.jpg`，旧文件自动备份到 `_old`
- **隐藏自检**：`LTX-GIF-Tool.exe --selftest <video>` 可配合 `LTX_GIF_SELFTEST_OUT` 等环境变量写自检结果

## v1.1 更新摘要

1. 高潮片段识别大幅提速：全片 20 分钟级 → 约 24 秒（MSFH-041.mp4，约 2 小时 14 分）
2. 新增候选缩略图墙，先看缩略图再选要生成的片段
3. 新增手动时间点 / 区间输入
4. GIF 命中点居中截取（前 40%）
5. 修复单张秒数不生效，参数实时同步
6. GIF / 静态帧 / 抽帧并行化
7. 版本号：界面标题 v1.1，exe ProductVersion 1.1.0.0，`VERSION.txt` = 1.1.0
8. **2027-01-01 修复重传**：程序版去掉写死的本机临时目录路径（不再传 `--runtime-tmpdir`，改用系统 `%TEMP%\_MEIxxxx`），`vision-venv` 改为自带 Python 3.12 运行时的自包含环境，解决别人电脑上打不开 / 精彩特写不可用的问题（版本号仍为 v1.1，程序包同名覆盖）

完整更新说明见 [CHANGELOG.md](CHANGELOG.md)。

## 目录结构

```
.
├── gif-tool.py             # 主程序（tkinter + tkinterdnd2，GUI / 候选预览 / 进度条 / 日志）
├── closeup.py              # 选帧：精彩特写（NudeNet）、高潮片段（screen_climax 快速粗筛）
├── gifgen.py               # 生成引擎：并行抽缩略图 / 并行压制 GIF（自动降档）/ 并行导出静态帧 / 手动时间解析
├── nude_runner.py          # NudeNet 检测脚本（给独立 vision-venv 的 python 用）
├── extract-gifs.ps1        # 旧版 GIF 压制脚本（v1.1 起仅保留兼容）
├── make-gif-icon.py        # 图标生成脚本
├── LTX-GIF-Tool.version.txt # exe 版本信息（PyInstaller VSVersionInfo）
├── VERSION.txt             # 版本号 1.1.0
├── build.bat               # PyInstaller 一键编译
├── assets/                 # gif-tool.ico / gif-tool.png
├── requirements.txt
├── CHANGELOG.md
└── LICENSE
```

## 快速开始

### 1. 环境要求

- Windows 10/11
- Python 3.12+（源码运行）；`pip install -r requirements.txt`
- ffmpeg / ffprobe：放在程序同目录，或设置环境变量 `LTX_FFMPEG` / `LTX_FFPROBE`（默认查找 `C:\ffmpeg\bin`）
- 可选：NudeNet 虚拟环境（`vision-venv\Scripts\python.exe`，并设置 `LTX_VISION_PY`），用于「精彩特写」打分

### 2. 源码运行

```bat
pip install -r requirements.txt
python gif-tool.py
```

### 3. 打包为单文件 exe

```bat
build.bat
```

产物位于 `dist\LTX-GIF-Tool.exe`（含版本信息 1.1.0.0）。

### 4. 直接下载成品

到本仓库的 **Releases** 页面（v1.1）下载：

| 文件 | 说明 |
|---|---|
| `LTX-GIF-Tool-v1.1-portable-win64.zip` | 程序版（约 207 MB，2027-01-01 修复重传版；内置 ffmpeg/ffprobe 与自包含 vision-venv，解压即用） |
| `LTX-GIF-Tool-v1.1-source.zip` | 源码包（与本仓库源码一致） |

> 注意：只有 2027-01-01 之后重新上传的 v1.1 程序版可以在别的电脑上正常运行，旧包请勿再使用（文件名相同，直接覆盖）。

## 实现说明

- frozen（PyInstaller onefile）时程序目录取 `dirname(sys.executable)`，而不是 `dirname(__file__)`（后者指向 `_MEI` 临时目录）
- 打包时不要传 `--runtime-tmpdir`（否则会把本机路径写死进 exe，别人电脑解压失败）；默认使用系统 `%TEMP%\_MEIxxxx`
- 成品包内的 `vision-venv` 是自带 Python 3.12 运行时的自包含环境（真实 `Scripts\python.exe` + `python312.dll` + 标准库 + NudeNet），不依赖创建 venv 时的本机 Python 路径，可整体拷到任意目录 / 盘符
- 输出目录名会做 Windows 非法字符安全化处理
- 选帧流程：`closeup.py` 计算候选帧 →（可选）`nude_runner.py` 打分 → 候选预览勾选 → `gifgen.py` 并行压制 GIF
- 缓存：`%TEMP%\ltx_gif_tool_cache\<md5(video|模式|v4)>.json`（只存候选）

## 免责声明

- 本项目仅供学习与个人效率用途，不提供、不托管任何受版权保护的内容。
- 使用者应确保处理的内容拥有合法授权，并自行承担因使用本工具产生的一切后果。

## License

[MIT](LICENSE)
