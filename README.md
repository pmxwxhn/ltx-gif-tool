# LTX 动图帧截取小工具（LTX GIF Tool）

从视频中自动挑选精彩帧并批量生成 GIF 的 Windows 桌面小工具：支持拖放/点选视频、实时进度条与日志、可配置输出目录，可选 NudeNet 画面打分辅助选帧。

> ⚠️ 仅限 18 岁以上成年人使用。请遵守你所在地区的法律法规及目标站点的版规。

## 功能特性

- **拖放即用**：拖入或点选一个/多个视频文件，批量生成 GIF
- **两种选帧模式**：均匀抽帧 / 精彩特写选帧（基于画面变化 + 可选 NudeNet 打分）
- **实时反馈**：后台压制，界面实时显示进度条与 ffmpeg 日志
- **输出可配**：默认输出到 `<程序目录>\动图\<视频文件名>\1.gif...`，可在界面修改输出根目录
- **隐藏自检**：`LTX-GIF-Tool.exe --selftest <video>` 可配合 `LTX_GIF_SELFTEST_OUT` 写自检结果

## 目录结构

```
.
├── gif-tool.py          # 主程序（tkinter + tkinterdnd2，GUI / 进度条 / 日志）
├── closeup.py           # 精彩特写选帧（含 NudeNet 私密部位打分 + 进度回调）
├── nude_runner.py       # NudeNet 检测脚本（给独立 vision-venv 的 python 用）
├── extract-gifs.ps1     # GIF 压制脚本（纯 ASCII，ffmpeg palettegen/paletteuse）
├── make-gif-icon.py     # 图标生成脚本
├── build.bat            # PyInstaller 一键编译
├── assets/              # gif-tool.ico / gif-tool.png
└── requirements.txt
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

产物位于 `dist\LTX-GIF-Tool.exe`。

## 实现说明

- frozen（PyInstaller onefile）时程序目录取 `dirname(sys.executable)`，而不是 `dirname(__file__)`（后者指向 `_MEI` 临时目录）
- 输出目录名会做 Windows 非法字符安全化处理
- 选帧流程：`closeup.py` 计算候选帧 →（可选）`nude_runner.py` 打分 → 取 top K → `extract-gifs.ps1` 压制 GIF

## 免责声明

- 本项目仅供学习与个人效率用途，不提供、不托管任何受版权保护的内容。
- 使用者应确保处理的内容拥有合法授权，并自行承担因使用本工具产生的一切后果。

## License

[MIT](LICENSE)
