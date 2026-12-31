# -*- coding: utf-8 -*-
"""LTX GIF 动图小工具 v1.1 — 拖视频/选视频 → 生成 GIF / 静态帧到可配置输出根目录

输出规则（默认输出根目录=程序所在目录）：
  <根目录>\\动图\\<视频文件名>\\1.gif, 2.gif ...
  <根目录>\\静态帧\\<视频文件名>\\fanart1.jpg, fanart2.jpg ...
支持多选视频；每个视频单独建一个以视频文件名（不含扩展名）命名的子文件夹。
实时显示分析/压制进度与日志。

选帧方式（开关）：
  精彩特写（NudeNet 优先）   —— 原逻辑：私密部位检出优先，其次肤色/动作精彩分
  识别高潮片段（音频+动作）  —— 新逻辑：音频响度/音高变化 + 1秒帧差动作 + 特写评分
  两个都不勾 → 全片均匀抽帧；两个开关互斥（勾一个会自动取消另一个）。

输出开关：
  生成动态 GIF（默认开） / 生成静态帧（默认关，张数单独设置 fanart1..fanartN）

版本：v1.1（2026-12-31）高潮片段快速粗筛 + 候选缩略图墙勾选/手填时间点 + 命中点居中截取 + 并行压制
      + 高潮片段识别 + 静态帧 fanart；v1.0 首发。
"""
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import hashlib
import json
import tempfile
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinterdnd2 import DND_FILES, TkinterDnD

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

if getattr(sys, "frozen", False):
    # PyInstaller onefile: __file__ 指向 _MEI 临时目录，程序所在目录必须用 sys.executable 取
    HERE = os.path.dirname(os.path.abspath(sys.executable))
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
BUNDLE = getattr(sys, "_MEIPASS", "")
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import closeup  # noqa: E402
import gifgen  # noqa: E402

# ---------- 配色（Obsidian Jade）----------
BG = "#0A1015"
CARD = "#122024"
CARD2 = "#182B30"
ACCENT = "#35D6B5"
INK = "#03211D"
TEXT = "#F2FAF8"
DIM = "#A9C6C1"
BORDER = "#28464A"
DROP_BG = "#0F1C20"

FFMPEG_CANDIDATES = [os.path.join(HERE, "ffmpeg.exe"), r"C:\ffmpeg\bin\ffmpeg.exe"]
FFPROBE_CANDIDATES = [os.path.join(HERE, "ffprobe.exe"), r"C:\ffmpeg\bin\ffprobe.exe"]


def pick_bin(cands, env_name):
    v = os.environ.get(env_name, "")
    if v and os.path.isfile(v):
        return v
    for c in cands:
        if os.path.isfile(c):
            return c
    return cands[-1]


FFMPEG = pick_bin(FFMPEG_CANDIDATES, "LTX_FFMPEG")
FFPROBE = pick_bin(FFPROBE_CANDIDATES, "LTX_FFPROBE")
closeup.set_ffmpeg(ffmpeg=FFMPEG, ffprobe=FFPROBE)

for _vp in (os.path.join(HERE, "vision-venv", "Scripts", "python.exe"),
            os.path.join(os.path.dirname(HERE), "vision-venv", "Scripts", "python.exe")):
    if os.path.isfile(_vp):
        closeup.VISION_PY = _vp
        break
for _nr in (os.path.join(HERE, "nude_runner.py"),
            os.path.join(os.path.dirname(HERE), "nude_runner.py")):
    if os.path.isfile(_nr):
        closeup.NUDE_RUNNER = _nr
        break

VIDEO_EXTS = (".mp4", ".mkv", ".avi", ".wmv", ".ts", ".m2ts")
DEFAULT_OUT_ROOT = HERE
GIF_SUBDIR = "动图"
STATIC_SUBDIR = "静态帧"
STATIC_RE = re.compile(r"^fanart(\d+)\.(jpg|jpeg|png)$", re.I)
APP_NAME = "LTX GIF 动图小工具"
APP_VERSION = "1.1"

# 命中点放在 GIF 前 40% 位置（前 2s / 后 3s，按 5 秒 GIF 计）
CLIMAX_LEAD = 0.40


def find_ps1():
    for c in (os.path.join(HERE, "extract-gifs.ps1"),
              os.path.join(os.path.dirname(HERE), "extract-gifs.ps1")):
        if os.path.isfile(c):
            return c
    return None


def safe_name(name):
    """视频文件名（去扩展名）作为文件夹名，去掉 Windows 非法字符。"""
    s = os.path.splitext(os.path.basename(name))[0]
    s = re.sub(r'[\\/:*?"<>|]', "_", s).strip().rstrip(".")
    return s or "未命名视频"


class GifTool(TkinterDnD.Tk):
    def __init__(self):
        super().__init__()
        self.title("%s v%s" % (APP_NAME, APP_VERSION))
        self.geometry("820x960")
        self.minsize(780, 900)
        self.configure(bg=BG)
        try:
            from PIL import Image as _Image
            _ico = os.path.join(HERE, "gif-tool.png")
            if not os.path.isfile(_ico):
                _ico = os.path.join(HERE, "assets", "gif-tool.png")
            if not os.path.isfile(_ico) and BUNDLE:
                _ico = os.path.join(BUNDLE, "gif-tool.png")
            if os.path.isfile(_ico):
                self.iconphoto(True, tk.PhotoImage(file=_ico))
        except Exception:
            pass
        self.videos = []
        self.running = False
        self.q = queue.Queue()
        self.status_var = tk.StringVar(value="就绪")
        self.progress_var = tk.DoubleVar(value=0.0)
        self._opts = {}
        self._build()
        # 界面参数变化时实时同步到本次运行（分析期间/预览确认前修改都生效）
        for _v in (self.gif_var, self.static_var, self.count_var, self.secs_var,
                   self.width_var, self.fps_var, self.maxmb_var, self.static_count_var):
            try:
                _v.trace_add("write", self._on_opt_change)
            except Exception:
                pass
        self.after(80, self._pump)

    # ---------------- UI ----------------
    def _build(self):
        frm = tk.Frame(self, bg=BG)
        frm.pack(fill="both", expand=True, padx=18, pady=14)

        tk.Label(frm, text="%s v%s" % (APP_NAME, APP_VERSION), font=("Microsoft YaHei UI", 20, "bold"),
                 fg=ACCENT, bg=BG).pack(anchor="w")
        tk.Label(frm, text="拖入或点击选择视频 → 按视频名分文件夹输出 动图 / 静态帧",
                 font=("Microsoft YaHei UI", 10), fg=DIM, bg=BG).pack(anchor="w", pady=(2, 10))

        # 参数变量（先建好，供下方控件和回调使用）
        self.closeup_var = tk.BooleanVar(value=True)
        self.climax_var = tk.BooleanVar(value=False)
        self.gif_var = tk.BooleanVar(value=True)
        self.static_var = tk.BooleanVar(value=False)
        self.count_var = tk.StringVar(value="12")
        self.secs_var = tk.StringVar(value="5")
        self.width_var = tk.StringVar(value="640")
        self.fps_var = tk.StringVar(value="6")
        self.maxmb_var = tk.StringVar(value="4.5")
        self.static_count_var = tk.StringVar(value="12")
        self.preview_var = tk.BooleanVar(value=True)
        self.manual_var = tk.StringVar(value="")

        # 拖放区
        self.drop = tk.Frame(frm, bg=DROP_BG, highlightbackground=BORDER,
                             highlightthickness=2, height=100)
        self.drop.pack(fill="x", pady=(0, 8))
        self.drop.pack_propagate(False)
        self.drop_label = tk.Label(self.drop, text="把视频文件拖到这里\n或点击此区域选择视频（可多选）",
                                   font=("Microsoft YaHei UI", 13), fg=DIM, bg=DROP_BG,
                                   justify="center", cursor="hand2")
        self.drop_label.pack(expand=True)
        self.drop.configure(cursor="hand2")
        for w in (self.drop, self.drop_label):
            w.bind("<Button-1>", lambda e: self.select_videos())
        self._bind_dnd(self.drop)

        # 按钮行
        btn_row = tk.Frame(frm, bg=BG, height=38)
        btn_row.pack(fill="x", pady=(0, 8))
        btn_row.pack_propagate(False)
        self._btn(btn_row, "选择视频…", self.select_videos, ACCENT, INK, width=14).pack(
            side="left", padx=(0, 8))
        self._btn(btn_row, "清空列表", self.clear_list, CARD2, TEXT, width=10).pack(side="left")

        # 视频列表
        list_card = tk.Frame(frm, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        list_card.pack(fill="both", pady=(0, 8))
        list_card.configure(height=130)
        list_card.pack_propagate(False)
        tk.Label(list_card, text="待处理视频", font=("Microsoft YaHei UI", 11, "bold"),
                 fg=TEXT, bg=CARD).pack(anchor="w", padx=10, pady=(6, 2))
        self.listbox = tk.Listbox(list_card, bg=CARD2, fg=TEXT, selectbackground="#1B4B46",
                                  selectforeground=TEXT, font=("Microsoft YaHei UI", 10),
                                  bd=0, highlightthickness=0, activestyle="none")
        self.listbox.pack(fill="both", expand=True, padx=10, pady=(0, 6))

        # 输出目录设置
        out_card = tk.Frame(frm, bg=CARD, highlightbackground=BORDER, highlightthickness=1, height=84)
        out_card.pack(fill="x", pady=(0, 8))
        out_card.pack_propagate(False)
        row_out = tk.Frame(out_card, bg=CARD)
        row_out.pack(fill="x", padx=10, pady=(8, 4))
        tk.Label(row_out, text="输出根目录", font=("Microsoft YaHei UI", 11, "bold"),
                 fg=TEXT, bg=CARD).pack(side="left")
        self.outdir_var = tk.StringVar(value=DEFAULT_OUT_ROOT)
        tk.Entry(row_out, textvariable=self.outdir_var, font=("Microsoft YaHei UI", 10),
                 bg=CARD2, fg=TEXT, bd=0, highlightthickness=1, highlightbackground=BORDER,
                 insertbackground=TEXT).pack(side="left", fill="x", expand=True, padx=(10, 8))
        self._btn(row_out, "浏览…", self.browse_outdir, CARD2, TEXT, width=7, height=1).pack(side="left")
        tk.Label(out_card, text="动图 → <根目录>\\动图\\<视频名>\\1.gif…　静态帧 → <根目录>\\静态帧\\<视频名>\\fanart1.jpg…（默认根目录=程序目录）",
                 font=("Microsoft YaHei UI", 9), fg=DIM, bg=CARD, wraplength=740,
                 justify="left").pack(anchor="w", padx=10, pady=(0, 4))

        # 参数区
        opts = tk.Frame(frm, bg=CARD, highlightbackground=BORDER, highlightthickness=1, height=152)
        opts.pack(fill="x", pady=(0, 8))
        opts.pack_propagate(False)
        row_sel = tk.Frame(opts, bg=CARD)
        row_sel.pack(fill="x", padx=10, pady=(8, 2))
        tk.Label(row_sel, text="选帧方式", font=("Microsoft YaHei UI", 10, "bold"),
                 fg=TEXT, bg=CARD).pack(side="left")
        self._check(row_sel, "精彩特写（NudeNet 优先）", self.closeup_var,
                    self._on_closeup).pack(side="left", padx=(10, 0))
        self._check(row_sel, "识别高潮片段（音频+动作）", self.climax_var,
                    self._on_climax).pack(side="left", padx=(10, 0))
        tk.Label(row_sel, text="（都不勾=均匀抽帧）", font=("Microsoft YaHei UI", 9),
                 fg=DIM, bg=CARD).pack(side="left", padx=(8, 0))
        row1 = tk.Frame(opts, bg=CARD)
        row1.pack(fill="x", padx=10, pady=(3, 4))
        self._spin(row1, "动图数量", self.count_var, 1, 60, 6)
        self._spin(row1, "单张秒数", self.secs_var, 1, 15, 6)
        self._spin(row1, "宽度 px", self.width_var, 240, 1280, 7, 80)
        self._spin(row1, "FPS", self.fps_var, 2, 20, 6)
        row2 = tk.Frame(opts, bg=CARD)
        row2.pack(fill="x", padx=10, pady=(0, 7))
        self._spin(row2, "单张上限 MB", self.maxmb_var, 1, 20, 6, 0.5)
        self._check(row2, "生成动态 GIF", self.gif_var).pack(side="left", padx=(6, 0))
        self._check(row2, "生成静态帧", self.static_var).pack(side="left", padx=(8, 0))
        tk.Frame(row2, bg=CARD, width=10, height=1).pack(side="left")
        self._spin(row2, "静态帧张数", self.static_count_var, 1, 120, 5)
        row3 = tk.Frame(opts, bg=CARD)
        row3.pack(fill="x", padx=10, pady=(0, 6))
        self._check(row3, "生成前预览候选", self.preview_var).pack(side="left")
        tk.Label(row3, text="手动时间点", font=("Microsoft YaHei UI", 10, "bold"),
                 fg=TEXT, bg=CARD).pack(side="left", padx=(12, 6))
        tk.Entry(row3, textvariable=self.manual_var, font=("Microsoft YaHei UI", 10),
                 bg=CARD2, fg=TEXT, bd=0, highlightthickness=1, highlightbackground=BORDER,
                 insertbackground=TEXT).pack(side="left", fill="x", expand=True, padx=(0, 8))
        tk.Label(row3, text="例: 12:34 或 15:20-15:26（留空=自动）", font=("Microsoft YaHei UI", 9),
                 fg=DIM, bg=CARD).pack(side="left")

        # 进度条 + 状态
        prog_card = tk.Frame(frm, bg=CARD, highlightbackground=BORDER, highlightthickness=1, height=58)
        prog_card.pack(fill="x", pady=(0, 8))
        prog_card.pack_propagate(False)
        tk.Label(prog_card, textvariable=self.status_var, font=("Microsoft YaHei UI", 10),
                 fg=TEXT, bg=CARD).pack(anchor="w", padx=10, pady=(8, 2))
        style = ttk.Style(self)
        style.theme_use("default")
        style.configure("Jade.Horizontal.TProgressbar", troughcolor=CARD2,
                        background=ACCENT, bordercolor=CARD2, lightcolor=ACCENT, darkcolor=ACCENT)
        self.pbar = ttk.Progressbar(prog_card, variable=self.progress_var, maximum=100,
                                    style="Jade.Horizontal.TProgressbar")
        self.pbar.pack(fill="x", padx=10, pady=(0, 8))

        # 操作栏
        action = tk.Frame(frm, bg=BG, height=38)
        action.pack(fill="x", pady=(0, 8))
        action.pack_propagate(False)
        self.gen_btn = self._btn(action, "开始生成", self.start, ACCENT, INK, width=16, height=34)
        self.gen_btn.pack(side="left", padx=(0, 10))
        self.open_btn = self._btn(action, "打开输出目录", self.open_output, CARD2, TEXT, width=14, height=34)
        self.open_btn.pack(side="left")

        # 运行日志
        log_card = tk.Frame(frm, bg="#050A0C", highlightbackground=BORDER, highlightthickness=1)
        log_card.pack(fill="both", expand=True)
        log_card.configure(height=150)
        log_card.pack_propagate(False)
        self.log_text = tk.Text(log_card, bg="#050A0C", fg="#DDF2EE",
                                font=("Consolas", 10), bd=0, highlightthickness=0,
                                wrap="word", insertbackground="#DDF2EE")
        self.log_text.pack(fill="both", expand=True, padx=10, pady=8)

    def _spin(self, parent, label, var, frm, to, width, increment=1):
        tk.Label(parent, text=label, font=("Microsoft YaHei UI", 11), fg=TEXT, bg=CARD).pack(side="left")
        tk.Spinbox(parent, from_=frm, to=to, increment=increment, width=width, textvariable=var,
                   font=("Microsoft YaHei UI", 11), bg=CARD2, fg=TEXT,
                   buttonbackground=CARD2, bd=0, highlightthickness=1,
                   highlightbackground=BORDER).pack(side="left", padx=(8, 16))

    def _check(self, parent, text, var, cmd=None):
        return tk.Checkbutton(parent, text=text, variable=var, command=cmd,
                              font=("Microsoft YaHei UI", 10), fg=TEXT, bg=CARD,
                              selectcolor=CARD2, activebackground=CARD, activeforeground=TEXT,
                              bd=0, highlightthickness=0, cursor="hand2")

    def _on_closeup(self):
        # 两个选帧开关互斥：勾了精彩特写就取消高潮片段
        if self.closeup_var.get():
            self.climax_var.set(False)

    def _on_climax(self):
        if self.climax_var.get():
            self.closeup_var.set(False)

    def _btn(self, parent, text, cmd, bg, fg, width=100, height=32):
        return tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg,
                         activebackground=CARD2 if bg == ACCENT else ACCENT,
                         activeforeground=TEXT if bg == ACCENT else INK,
                         font=("Microsoft YaHei UI", 11, "bold"),
                         width=width, height=height, bd=0, relief="flat", cursor="hand2")

    def _read_params(self):
        """在主线程读取当前界面参数；返回 (dict, err)。"""
        gif_on = bool(self.gif_var.get())
        static_on = bool(self.static_var.get())
        if not gif_on and not static_on:
            return None, "请至少勾选「生成动态 GIF」或「生成静态帧」中的一项"
        try:
            count = max(1, min(60, int(self.count_var.get()))) if gif_on else 0
            frame_count = max(1, min(120, int(self.static_count_var.get()))) if static_on else 0
            secs = max(1, min(15, int(self.secs_var.get()))) if gif_on else 1
            width = max(240, min(1280, int(self.width_var.get()))) if gif_on else 640
            fps = max(2, min(20, int(self.fps_var.get()))) if gif_on else 6
            maxmb = float(self.maxmb_var.get()) if gif_on else 4.5
        except Exception:
            return None, "参数不合法，请检查数字"
        if gif_on and maxmb <= 0:
            return None, "单张上限 MB 必须大于 0"
        return {"gif_on": gif_on, "static_on": static_on, "count": count,
                "frame_count": frame_count, "secs": secs, "width": width,
                "fps": fps, "maxmb": maxmb}, ""

    def _sync_opts(self, *args):
        opts = getattr(self, "_opts", None)
        if not opts:
            return
        p, err = self._read_params()
        if not err:
            opts.update(p)

    def _on_opt_change(self, *args):
        self._sync_opts()

    def log(self, msg):
        self.q.put(("log", str(msg)))

    def _pump(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "log":
                    if data.startswith("__PROGRESS__|"):
                        p = data.split("|")
                        try:
                            self.progress_var.set(float(p[1]))
                        except Exception:
                            pass
                        self.status_var.set(p[2] if len(p) > 2 else "")
                    elif data.startswith("__STATUS__|"):
                        self.status_var.set(data.split("|", 1)[1])
                    elif data.startswith("__DONE__|"):
                        parts = data.split("|")
                        ok = parts[1] == "OK"
                        cancel = parts[1] == "CANCEL"
                        if cancel:
                            self.status_var.set("已取消")
                        else:
                            self.status_var.set("全部完成！" if ok else "部分失败，请看日志")
                        self.progress_var.set(100.0 if ok else self.progress_var.get())
                        self.log_text.insert("end", "[%s] %s\n" % (
                            time.strftime("%H:%M:%S"),
                            "已取消" if cancel else ("全部完成！" if ok else "部分失败，请看上面的日志")))
                        self.drop_label.configure(
                            text="已取消" if cancel else ("完成：" + ("全部成功" if ok else "有失败")),
                            fg=ACCENT)
                        if getattr(self, "_selftest", False):
                            outp = os.environ.get("LTX_GIF_SELFTEST_OUT", "")
                            if outp:
                                try:
                                    with open(outp, "w", encoding="utf-8") as f:
                                        f.write("status=" + self.status_var.get() + "\n")
                                        f.write("progress=" + str(self.progress_var.get()) + "\n")
                                        f.write("VERSION=" + APP_VERSION + "\n")
                                        f.write("HERE=" + HERE + "\n")
                                        f.write("FFMPEG=" + FFMPEG + "\n")
                                        f.write("VISION_PY=" + str(closeup.VISION_PY) + "\n")
                                        f.write("NUDE_RUNNER=" + str(closeup.NUDE_RUNNER) + "\n")
                                        f.write("OUTDIR=" + self.outdir_var.get() + "\n")
                                        f.write("CLOSEUP=" + str(bool(self.closeup_var.get())) + "\n")
                                        f.write("CLIMAX=" + str(bool(self.climax_var.get())) + "\n")
                                        f.write("GIF=" + str(bool(self.gif_var.get())) + "\n")
                                        f.write("STATIC=" + str(bool(self.static_var.get())) + "\n")
                                        f.write("STATIC_COUNT=" + self.static_count_var.get() + "\n")
                                        f.write("SECS=" + self.secs_var.get() + "\n")
                                        f.write("WIDTH=" + self.width_var.get() + "\n")
                                        f.write("FPS=" + self.fps_var.get() + "\n")
                                        f.write("MAXMB=" + self.maxmb_var.get() + "\n")
                                        f.write("MANUAL=" + str(getattr(self, "_manual_text", "")) + "\n")
                                        f.write("PREVIEW=" + str(bool(self.preview_var.get())) + "\n")
                                        f.write("LEAD=" + str(CLIMAX_LEAD) + "\n")
                                        files = []
                                        base = self.outdir_var.get().strip() or DEFAULT_OUT_ROOT
                                        for sub in (GIF_SUBDIR, STATIC_SUBDIR):
                                            root = os.path.join(base, sub)
                                            for dp, dn, fn in os.walk(root):
                                                for ff in fn:
                                                    files.append(os.path.relpath(
                                                        os.path.join(dp, ff), base))
                                        f.write("FILES--\n" + "\n".join(sorted(files)) + "\n")
                                        f.write("LOG--\n" + self.log_text.get("1.0", "end"))
                                except Exception:
                                    pass
                            self.after(300, self.destroy)
                    else:
                        self.log_text.insert("end", "[%s] %s\n" % (time.strftime("%H:%M:%S"), data))
                    self.log_text.see("end")
                elif kind == "preview":
                    self._show_preview(data)
        except queue.Empty:
            pass
        self.after(80, self._pump)

    # ---------------- 候选预览对话框 ----------------
    def _ask_preview(self, video, cands, mode, need):
        """工作线程调用：抽缩略图后请主线程弹窗；返回候选列表 / "auto" / None(取消)。"""
        order = closeup.preview_order(cands, mode, limit=40)
        if not order:
            return "auto"
        tmp = tempfile.mkdtemp(prefix="ltxprev_")
        thumbs = gifgen.extract_thumbnails(FFMPEG, video, [float(c[0]) for c in order], tmp,
                                           width=192, max_workers=8)
        data = {"event": threading.Event(), "result": "auto", "video": video,
                "cands": order, "thumbs": thumbs, "dir": tmp, "mode": mode,
                "need": max(1, int(need or 1))}
        self.q.put(("preview", data))
        data["event"].wait()
        return data["result"]

    def _show_preview(self, data):
        from PIL import Image, ImageTk
        cands, thumbs, mode, need = data["cands"], data["thumbs"], data["mode"], data["need"]
        win = tk.Toplevel(self)
        win.title("选择要生成的片段 — %s" % os.path.basename(data["video"]))
        win.geometry("900x680")
        win.minsize(820, 560)
        win.configure(bg=BG)
        win.transient(self)
        win.protocol("WM_DELETE_WINDOW", lambda: self._close_preview(data, None))
        tk.Label(win, text="分析完成：%d 个候选，按%s从高到低排列。点缩略图或勾选框选择片段（默认已勾选前 %d 个）；点「开始生成」才会压制。" % (
            len(cands), "高潮分" if mode == "climax" else "精彩分/私密检出", min(need, len(cands))),
            font=("Microsoft YaHei UI", 10), fg=TEXT, bg=BG, wraplength=860,
            justify="left").pack(anchor="w", padx=14, pady=(12, 6))
        bar = tk.Frame(win, bg=BG)
        bar.pack(fill="x", padx=14, pady=(0, 6))
        tk.Label(bar, text="已勾选", font=("Microsoft YaHei UI", 10), fg=DIM, bg=BG).pack(side="left")
        cnt_var = tk.StringVar(value="0 / %d" % len(cands))
        tk.Label(bar, textvariable=cnt_var, font=("Microsoft YaHei UI", 10, "bold"),
                 fg=ACCENT, bg=BG).pack(side="left", padx=(4, 14))
        vars_ = [tk.BooleanVar(value=(i < need)) for i in range(len(cands))]
        self._preview_imgs = []
        card_vars = []

        def _refresh():
            cnt_var.set("%d / %d" % (sum(1 for v in vars_ if v.get()), len(cands)))
            for idx, cv in enumerate(card_vars):
                try:
                    cv.configure(highlightbackground=ACCENT if vars_[idx].get() else BORDER)
                except Exception:
                    pass

        def _set_all(val):
            for i, v in enumerate(vars_):
                v.set(val if val is not None else (i < need))
            _refresh()

        def _toggle(idx):
            vars_[idx].set(not vars_[idx].get())
            _refresh()

        for txt, val in (("全选", True), ("全不选", False), ("按分数选前 %d" % need, None)):
            self._btn(bar, txt, lambda v=val: _set_all(v), CARD2, TEXT, width=12, height=1).pack(
                side="left", padx=(0, 6))
        ok_btn = self._btn(bar, "开始生成", self._ok_preview(data, vars_), ACCENT, INK, width=12, height=1)
        self._btn(bar, "取消", lambda: self._close_preview(data, None), CARD2, TEXT, width=8, height=1).pack(
            side="right", padx=(6, 0))
        ok_btn.pack(side="right")

        wrap = tk.Frame(win, bg=BG)
        wrap.pack(fill="both", expand=True, padx=(8, 2), pady=(0, 10))
        canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0, bd=0)
        vsb = ttk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        grid = tk.Frame(canvas, bg=BG)
        canvas.create_window((0, 0), window=grid, anchor="nw")
        cols = 3
        tw = 208
        for i, c in enumerate(cands):
            card = tk.Frame(grid, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
            card.grid(row=i // cols, column=i % cols, padx=6, pady=6, sticky="n")
            card_vars.append(card)
            clickable = [card]
            try:
                if thumbs[i] and os.path.isfile(thumbs[i]):
                    im = Image.open(thumbs[i]).convert("RGB")
                    im.thumbnail((tw, 112))
                    ph = ImageTk.PhotoImage(im)
                    self._preview_imgs.append(ph)
                    img_lbl = tk.Label(card, image=ph, bg=CARD, cursor="hand2")
                    img_lbl.pack(padx=4, pady=(4, 2))
                    clickable.append(img_lbl)
                else:
                    img_lbl = tk.Label(card, text="（无缩略图）", font=("Microsoft YaHei UI", 9), fg=DIM,
                                       bg=CARD, width=22, height=6, cursor="hand2")
                    img_lbl.pack(padx=4, pady=(4, 2))
                    clickable.append(img_lbl)
            except Exception:
                img_lbl = tk.Label(card, text="（无缩略图）", font=("Microsoft YaHei UI", 9), fg=DIM,
                                   bg=CARD, width=22, height=6, cursor="hand2")
                img_lbl.pack(padx=4, pady=(4, 2))
                clickable.append(img_lbl)
            if mode == "climax" and len(c) > closeup.CLIMAX_SCORE:
                info = "%s  %d. 高潮分 %.2f" % (closeup._fmt(c[0]), i + 1, float(c[closeup.CLIMAX_SCORE]))
                sub = "音频 %.0fHz/%.0fdB（标准差 %.0f）动作 %.0f%%" % (
                    float(c[closeup.CLIMAX_PITCH]), float(c[closeup.CLIMAX_RMS]),
                    float(c[closeup.CLIMAX_PITCH_STD]), float(c[closeup.CLIMAX_MOTION]) * 100)
            else:
                fq = max([c[7] if len(c) > 7 else 0.0, c[9] if len(c) > 9 else 0.0,
                          c[11] if len(c) > 11 else 0.0] or [0.0])
                info = "%s  %d. 精彩分 %.2f" % (closeup._fmt(c[0]), i + 1, float(c[1]))
                sub = "特写 %.2f  私密检出 %.2f" % (float(c[2]) if len(c) > 2 else 0.0, fq or 0.0)
            tk.Checkbutton(card, text=info, variable=vars_[i], command=_refresh,
                           font=("Microsoft YaHei UI", 10, "bold"), fg=TEXT, bg=CARD,
                           selectcolor=CARD2, activebackground=CARD, activeforeground=TEXT,
                           bd=0, highlightthickness=0, cursor="hand2").pack(anchor="w", padx=4, pady=(0, 0))
            sub_lbl = tk.Label(card, text=sub, font=("Microsoft YaHei UI", 8), fg=DIM, bg=CARD,
                               cursor="hand2")
            sub_lbl.pack(anchor="w", padx=6, pady=(0, 5))
            clickable.append(sub_lbl)
            # 点缩略图/卡片任意非勾选框区域都能切换选择
            for _w in clickable:
                _w.bind("<Button-1>", lambda e, idx=i: _toggle(idx))
        grid.update_idletasks()
        canvas.configure(scrollregion=canvas.bbox("all"))
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units"))
        self._preview_win = win
        _refresh()

    def _ok_preview(self, data, vars_):
        def _go():
            p, err = self._read_params()
            if err:
                messagebox.showwarning("提示", err)
                return
            if getattr(self, "_opts", None):
                self._opts.update(p)
            sel = [c for c, v in zip(data["cands"], vars_) if v.get()]
            self._close_preview(data, sel)
        return _go

    def _close_preview(self, data, result):
        data["result"] = result
        try:
            if getattr(self, "_preview_win", None) is not None:
                self._preview_win.destroy()
        except Exception:
            pass
        self._preview_win = None
        self._preview_imgs = []
        try:
            shutil.rmtree(data.get("dir", ""), ignore_errors=True)
        except Exception:
            pass
        data["event"].set()

    # ---------------- 拖放 / 选择 ----------------
    def _bind_dnd(self, widget):
        widget.drop_target_register(DND_FILES)
        widget.dnd_bind("<<Drop>>", self.on_drop)
        widget.dnd_bind("<<DragEnter>>", lambda e: self.drop.configure(bg="#163B38"))
        widget.dnd_bind("<<DragLeave>>", lambda e: self.drop.configure(bg=DROP_BG))

    def on_drop(self, event):
        raw = event.data or ""
        try:
            paths = self.tk.splitlist(raw)
        except Exception:
            paths = [raw]
        self.add_videos(paths)

    def select_videos(self):
        paths = filedialog.askopenfilenames(
            title="选择视频文件",
            filetypes=[("视频文件", "*.mp4 *.mkv *.avi *.wmv *.ts *.m2ts"), ("所有文件", "*.*")])
        if paths:
            self.add_videos(paths)

    def browse_outdir(self):
        d = filedialog.askdirectory(title="选择输出根目录")
        if d:
            self.outdir_var.set(d)

    def add_videos(self, paths):
        added = 0
        for p in paths:
            p = str(p).strip().strip("{}")
            if not os.path.isfile(p):
                continue
            if not p.lower().endswith(VIDEO_EXTS):
                self.log("跳过非视频文件: " + os.path.basename(p))
                continue
            ap = os.path.abspath(p)
            if ap not in self.videos:
                self.videos.append(ap)
                self.listbox.insert("end", os.path.basename(ap))
                added += 1
        self.log("已添加 %d 个视频，当前共 %d 个" % (added, len(self.videos)))

    def clear_list(self):
        self.videos.clear()
        self.listbox.delete(0, "end")

    def open_output(self):
        root = self.outdir_var.get().strip() or DEFAULT_OUT_ROOT
        if os.path.isdir(root):
            os.startfile(root)
        else:
            messagebox.showinfo("提示", "输出目录还不存在: " + root)

    # ---------------- 生成 ----------------
    def start(self):
        if self.running:
            return
        if not self.videos:
            messagebox.showwarning("提示", "请先选择或拖入视频文件")
            return
        use_closeup = bool(self.closeup_var.get())
        use_climax = bool(self.climax_var.get())
        if use_climax:
            use_closeup = False          # 选帧开关互斥：高潮片段优先
        if not os.path.isfile(FFMPEG):
            messagebox.showerror("错误", "找不到 ffmpeg.exe: " + FFMPEG)
            return
        params, err = self._read_params()
        if err:
            messagebox.showwarning("提示", err)
            return
        gif_on, static_on = params["gif_on"], params["static_on"]
        count, frame_count = params["count"], params["frame_count"]
        secs, width, fps, maxmb = params["secs"], params["width"], params["fps"], params["maxmb"]
        out_root = self.outdir_var.get().strip() or DEFAULT_OUT_ROOT
        # 绝对路径本身含盘符冒号，只校验各段名称（去掉盘符和分隔符）
        _tail = re.sub(r'^[A-Za-z]:[\\/]', '', out_root)
        if any(c in _tail for c in ':*?"<>|'):
            messagebox.showwarning("提示", "输出根目录含非法字符")
            return
        try:
            os.makedirs(out_root, exist_ok=True)
        except Exception as e:
            messagebox.showerror("错误", "无法创建输出根目录: " + str(e))
            return
        self.running = True
        self.gen_btn.configure(text="生成中…", state="disabled")
        self.progress_var.set(0.0)
        self.status_var.set("准备开始…")
        self.log_text.delete("1.0", "end")
        outs = []
        if gif_on:
            outs.append("动态 GIF %d 张（%ds / %dpx / %d fps / ≤%.1fMB）" % (count, secs, width, fps, maxmb))
        if static_on:
            outs.append("静态帧 %d 张（fanartN.jpg）" % frame_count)
        modes = []
        if use_closeup:
            modes.append("精彩特写（NudeNet 优先）")
        if use_climax:
            modes.append("高潮片段（音频+动作）")
        if not modes:
            modes.append("均匀抽帧")
        manual = self.manual_var.get().strip() or None
        preview_on = bool(self.preview_var.get())
        if manual:
            modes.append("手动时间")
        elif preview_on and (use_closeup or use_climax):
            modes.append("先生成候选缩略图供勾选")
        self._manual_text = manual or ""
        opts = dict(params)
        opts.update({"out_root": out_root, "use_closeup": use_closeup, "use_climax": use_climax,
                     "preview_on": preview_on, "manual": manual})
        self._opts = opts
        self.log("开始生成：%d 个视频；输出：%s；选帧：%s" % (
            len(self.videos), " + ".join(outs), " + ".join(modes)))
        self.log("输出根目录: " + out_root)
        if gif_on:
            self.log("GIF 以命中点为中心截取（命中点前 %d%%、后 %d%%）；GIF/静态帧并行压制/导出" % (
                int(CLIMAX_LEAD * 100), int(round((1 - CLIMAX_LEAD) * 100))))
        t = threading.Thread(target=self._worker,
                             args=(list(self.videos), opts),
                             daemon=True)
        t.start()

    def _progress(self, pct, status=None):
        self.q.put(("log", "__PROGRESS__|%.1f|%s" % (max(0, min(100, pct)), status or "")))

    def _load_or_build_cands(self, video, use_closeup, use_climax):
        """返回带所需字段的候选列表（缓存按 视频+选帧模式 存）或 None。"""
        mode = ("c" if use_closeup else "") + ("h" if use_climax else "")
        need_len = closeup.CLIMAX_LEN if use_climax else 15
        cache_dir = os.path.join(tempfile.gettempdir(), "ltx_gif_tool_cache")
        os.makedirs(cache_dir, exist_ok=True)
        # 高潮模式改用 v4 粗筛结果，旧缓存不复用，避免新旧评分混用
        vkey = "v4" if use_climax else "v3"
        key = hashlib.md5((video + "|" + mode + "|" + vkey).encode("utf-8")).hexdigest()[:12]
        cache = os.path.join(cache_dir, key + ".json")
        try:
            with open(cache, "r", encoding="utf-8") as f:
                c = json.load(f)
            cc = c.get("cands") or []
            if cc and all(len(x) >= need_len for x in cc):
                self.log("复用上次的选帧分析缓存（%s）" % mode)
                return cc
        except Exception:
            pass

        if use_climax:
            self.log("正在快速粗筛高潮片段：先只听音轨，再对候选段做局部动作 + 画面特写"
                     "（11 分钟片约 20 秒；2 小时片约 2~4 分钟）…")
            cands = closeup.screen_climax(video, log=self.log)
        else:
            self.log("正在分析画面挑选精彩特写（并行抽帧，首次约 1-5 分钟，进度见下方）…")
            cands = closeup.analyze(video, log=self.log)
            if cands:
                cands = closeup.ensure_vision(video, cands, log=self.log)
        if not cands:
            self.log("画面分析无结果，退回均匀抽帧")
            return None
        try:
            with open(cache, "w", encoding="utf-8") as f:
                json.dump({"cands": cands, "mode": mode, "v": 4}, f)
        except Exception:
            pass
        return cands

    def _worker(self, videos, opts):
        ok_all = True
        n = len(videos)
        selftest = getattr(self, "_selftest", False)
        use_closeup = opts["use_closeup"]
        use_climax = opts["use_climax"]
        out_root = opts["out_root"]
        preview_on = opts["preview_on"]
        manual = opts["manual"]

        def _apply_opts():
            """从 opts 读取最新界面参数（主线程在参数变化/预览确认时更新 opts）。"""
            return (opts["gif_on"], opts["static_on"], opts["count"], opts["frame_count"],
                    opts["secs"], opts["width"], opts["fps"], opts["maxmb"])

        for idx, video in enumerate(videos):
            gif_on, static_on, count, frame_count, secs, width, fps, maxmb = _apply_opts()
            vname = safe_name(video)
            gif_dir = os.path.join(out_root, GIF_SUBDIR, vname)
            static_dir = os.path.join(out_root, STATIC_SUBDIR, vname)
            base_pct = idx * 100.0 / n
            span = 100.0 / n
            self.q.put(("log", "__STATUS__|[%d/%d] %s — 准备中…" % (idx + 1, n, vname)))
            self.log("=== [%d/%d] %s ===" % (idx + 1, n, os.path.basename(video)))
            if gif_on:
                self.log("动图目录: " + gif_dir)
            if static_on:
                self.log("静态帧目录: " + static_dir)
            self._progress(base_pct + 1, "[%d/%d] %s — 准备中" % (idx + 1, n, vname))

            dur = closeup._duration(video)
            mode_name = "climax" if use_climax else "closeup"
            # ---------- 选帧分析（候选与数量无关，可复用于 GIF / 静态帧）；手填时间点时跳过分析 ----------
            cands = None
            if manual is None and (use_closeup or use_climax):
                try:
                    cands = self._load_or_build_cands(video, use_closeup, use_climax)
                except Exception as e:
                    self.log("选帧分析失败(%s)，退回均匀抽帧" % e)
                    cands = None

            # ---------- 决定时间点：手动 > 预览勾选 > 自动高分 ----------
            picks = None        # [{"t":秒, "start":None或秒, "end":None或秒}]，显式选择时 GIF/静态帧共用
            if manual is not None:
                try:
                    mm = gifgen.parse_manual_times(manual, dur or 0.0)
                except ValueError as e:
                    self.log("手动时间点无效(%s)，改用自动选择" % e)
                    mm = None
                if mm:
                    picks = mm
                    self.log("使用手动时间点 %d 个：%s" % (
                        len(picks), ", ".join(p["label"] for p in picks)))
            # 分析期间用户可能改了参数：弹预览/开始选帧前取最新值
            gif_on, static_on, count, frame_count, secs, width, fps, maxmb = _apply_opts()
            if picks is None and cands and preview_on and not selftest:
                try:
                    sel = self._ask_preview(video, cands, mode_name,
                                            max(count if gif_on else 1,
                                                frame_count if static_on else 1))
                except Exception as e:
                    self.log("候选预览失败(%s)，按自动高分继续" % e)
                    sel = "auto"
                if sel is None:
                    self.log("已取消本次生成")
                    self.q.put(("log", "__DONE__|CANCEL"))
                    self.running = False
                    self.after(0, lambda: self.gen_btn.configure(text="开始生成", state="normal"))
                    return
                if isinstance(sel, list):
                    if not sel:
                        self.log("没有勾选任何候选，跳过该视频")
                        self._progress(base_pct + span, "[%d/%d] %s — 已跳过" % (idx + 1, n, vname))
                        continue
                    picks = [{"t": float(c[0]), "start": None, "end": None} for c in sel]
                    picks.sort(key=lambda p: p["t"])
                    self.log("已勾选 %d 个候选：%s" % (
                        len(picks), ", ".join(closeup._fmt(p["t"]) for p in picks)))

            # 预览期间用户可能在主界面改了单张秒数/张数/宽度/FPS/上限：确认后以最新值为准
            gif_on, static_on, count, frame_count, secs, width, fps, maxmb = _apply_opts()
            if gif_on:
                self.log("本次实际使用：动态 GIF 单张 %ds / %dpx / %d fps / ≤%.1fMB" % (
                    secs, width, fps, maxmb))
            elif static_on:
                self.log("本次实际使用：仅生成静态帧（%d 张）" % frame_count)

            gif_picks = []
            static_times = []
            if picks is not None:
                # 勾选/手填：按所选数量生成（张数以所选为准）
                if gif_on:
                    gif_picks = picks
                if static_on:
                    static_times = [float(p["t"]) for p in picks]
            else:
                auto_picks = None
                if cands:
                    try:
                        if use_climax and len(cands[0]) > closeup.CLIMAX_SCORE:
                            def _pick(k):
                                return closeup.pick_climax(cands, k, log=self.log)
                        else:
                            def _pick(k):
                                return closeup.pick_highlight(cands, k, log=self.log)
                        if gif_on:
                            auto_picks = _pick(count)
                            if auto_picks:
                                gif_picks = [{"t": float(c[0]), "start": None, "end": None}
                                             for c in auto_picks]
                        if static_on:
                            ps = auto_picks if (gif_on and frame_count == count) else _pick(frame_count)
                            if ps:
                                static_times = [float(c[0]) for c in ps]
                    except Exception as e:
                        self.log("选帧失败(%s)，退回均匀抽帧" % e)
                if gif_on and not gif_picks:
                    if use_closeup or use_climax:
                        self.log("选帧无结果，退回均匀抽帧")
                    if dur > 0:
                        st, en = dur * 0.03, dur * 0.97
                        step = (en - st) / max(1, count)
                        gif_picks = [{"t": st + step * i + step / 2.0, "start": None, "end": None}
                                     for i in range(count)]
                if static_on and not static_times:
                    if use_closeup or use_climax:
                        self.log("静态帧选帧无结果，退回均匀抽帧")
                    if dur > 0:
                        st, en = dur * 0.03, dur * 0.97
                        step = (en - st) / max(1, frame_count)
                        static_times = [st + step * i + step / 2.0 for i in range(frame_count)]
                    else:
                        self.log("读不到视频时长，无法生成静态帧")

            sel_frac = 0.35 if gif_on else 0.45
            self._progress(base_pct + span * sel_frac, "[%d/%d] %s — 选帧完成" % (idx + 1, n, vname))

            # ---------- 动态 GIF ----------
            gif_ok = True
            if gif_on:
                try:
                    os.makedirs(gif_dir, exist_ok=True)
                except Exception as e:
                    gif_ok = False
                    self.log("无法创建动图目录(%s)" % e)
                if gif_ok:
                    try:
                        olds = [f for f in os.listdir(gif_dir) if f.lower().endswith(".gif")]
                        if olds:
                            bak = os.path.join(gif_dir, "_old")
                            os.makedirs(bak, exist_ok=True)
                            for f in olds:
                                try:
                                    shutil.move(os.path.join(gif_dir, f), os.path.join(bak, f))
                                except Exception:
                                    pass
                            self.log("旧 GIF 已备份到 _old（%d 个）" % len(olds))
                    except Exception:
                        pass

                    try:
                        # 并行压制：每张 GIF 独立 ffmpeg，命中点居中（前 40%），逐张自动降档
                        jobs = []
                        for gi, pk in enumerate(gif_picks):
                            gs, ge = pk.get("start"), pk.get("end")
                            if gs is not None and ge is not None:
                                gsecs = max(0.5, min(float(secs), float(ge) - float(gs)))
                                start = float(gs)
                            else:
                                gsecs = float(secs)
                                start = gifgen.center_start(pk["t"], gsecs, dur or 0.0, CLIMAX_LEAD)
                            jobs.append({"index": gi + 1, "name": "%d.gif" % (gi + 1),
                                         "out": os.path.join(gif_dir, "%d.gif" % (gi + 1)),
                                         "start": start, "secs": gsecs})
                        total_g = len(jobs)
                        if gif_picks:
                            self.log("GIF 起始时间（命中点居中，前 %d%%）: %s" % (
                                int(CLIMAX_LEAD * 100),
                                ", ".join("%s(命中 %s)" % (closeup._fmt(j["start"]),
                                                          closeup._fmt(pk["t"]))
                                          for j, pk in zip(jobs, gif_picks))))

                        def _pg(done_i, total_i, r):
                            pct = base_pct + span * (sel_frac + 0.40 * done_i / max(1, total_i))
                            self._progress(pct, "[%d/%d] %s — 压制 GIF %d/%d" % (
                                idx + 1, n, vname, done_i, total_i))

                        gres = gifgen.make_gifs(FFMPEG, video, jobs, width, fps, maxmb,
                                                log=self.log, progress=_pg)
                        ok_n = sum(1 for r in gres if r["ok"])
                        if ok_n == 0 or not gres:
                            gif_ok = False
                            self.log("GIF 生成失败：0 张成功")
                        else:
                            try:
                                for f in os.listdir(gif_dir):
                                    if "_watermark" in f.lower() and f.lower().endswith((".jpg", ".jpeg", ".png")):
                                        os.remove(os.path.join(gif_dir, f))
                            except Exception:
                                pass
                            ng = len([f for f in os.listdir(gif_dir) if f.lower().endswith(".gif")])
                            self.log("完成：%d 张 GIF → %s" % (ng, gif_dir))
                            if ok_n < total_g:
                                gif_ok = False
                                self.log("注意：GIF 只成功 %d/%d 张" % (ok_n, total_g))
                    except Exception as e:
                        gif_ok = False
                        self.log("GIF 生成异常: %s" % e)
                if not gif_ok:
                    ok_all = False

            # ---------- 静态帧（fanart1.jpg ...） ----------
            static_ok = True
            if static_on:
                static_pct0 = 0.82 if gif_on else 0.45
                static_pct_span = 0.18 if gif_on else 0.55
                try:
                    if not static_times:
                        static_ok = False
                        self.log("没有可用的静态帧时间点")
                    else:
                        os.makedirs(static_dir, exist_ok=True)
                        try:
                            olds = [f for f in os.listdir(static_dir) if STATIC_RE.match(f)]
                            if olds:
                                bak = os.path.join(static_dir, "_old")
                                os.makedirs(bak, exist_ok=True)
                                for f in olds:
                                    try:
                                        shutil.move(os.path.join(static_dir, f), os.path.join(bak, f))
                                    except Exception:
                                        pass
                                self.log("旧静态帧已备份到 _old（%d 个）" % len(olds))
                        except Exception:
                            pass
                        total = len(static_times)
                        fjobs = [{"index": i + 1, "name": "fanart%d.jpg" % (i + 1),
                                  "out": os.path.join(static_dir, "fanart%d.jpg" % (i + 1)),
                                  "t": float(t)} for i, t in enumerate(static_times)]

                        def _spg(done_i, total_i, r):
                            self._progress(
                                base_pct + span * (static_pct0 + static_pct_span * done_i / max(1, total_i)),
                                "[%d/%d] %s — 静态帧 %d/%d" % (idx + 1, n, vname, done_i, total_i))

                        fres = gifgen.make_frames(FFMPEG, video, fjobs, log=self.log, progress=_spg)
                        made = sum(1 for r in fres if r["ok"])
                        if made == 0:
                            static_ok = False
                            self.log("静态帧生成失败：0 张成功")
                        else:
                            self.log("完成：%d 张静态帧 → %s（fanart1.jpg…fanart%d.jpg）" % (
                                made, static_dir, made))
                            if made < total:
                                static_ok = False
                                self.log("注意：静态帧只成功 %d/%d 张" % (made, total))
                except Exception as e:
                    static_ok = False
                    self.log("静态帧生成异常: %s" % e)
                if not static_ok:
                    ok_all = False

            video_ok = (gif_ok if gif_on else True) and (static_ok if static_on else True)
            if video_ok:
                self._progress(base_pct + span, "[%d/%d] %s — 完成" % (idx + 1, n, vname))
            else:
                self._progress(base_pct + span, "[%d/%d] %s — 有失败" % (idx + 1, n, vname))
        self.q.put(("log", "__DONE__|" + ("OK" if ok_all else "FAIL")))
        self.running = False
        self.after(0, lambda: self.gen_btn.configure(text="开始生成", state="normal"))


def main():
    app = GifTool()
    if "--selftest" in sys.argv:
        # 隐藏自检模式：LTX-GIF-Tool.exe --selftest <video> [video...]
        i = sys.argv.index("--selftest")
        vids = [a for a in sys.argv[i + 1:] if os.path.isfile(a)]
        app._selftest = True
        app.videos = vids
        for v in vids:
            app.listbox.insert("end", os.path.basename(v))
        app.count_var.set("2")
        app.secs_var.set(os.environ.get("LTX_GIF_SELFTEST_SECS") or "2")
        app.closeup_var.set(os.environ.get("LTX_GIF_SELFTEST_CLOSEUP") == "1")
        app.climax_var.set(os.environ.get("LTX_GIF_SELFTEST_CLIMAX") == "1")
        app.gif_var.set(os.environ.get("LTX_GIF_SELFTEST_NOGIF") != "1")
        app.static_var.set(os.environ.get("LTX_GIF_SELFTEST_FRAMES") == "1")
        app.static_count_var.set(os.environ.get("LTX_GIF_SELFTEST_STATIC_COUNT") or "2")
        _oroot = os.environ.get("LTX_GIF_SELFTEST_OUTDIR", "")
        if _oroot:
            os.makedirs(_oroot, exist_ok=True)
            app.outdir_var.set(_oroot)
        app.preview_var.set(os.environ.get("LTX_GIF_SELFTEST_PREVIEW") == "1")
        _manual = os.environ.get("LTX_GIF_SELFTEST_MANUAL", "")
        if _manual:
            app.manual_var.set(_manual)
        app.after(500, app.start)
        app.mainloop()
        return
    app.mainloop()


if __name__ == "__main__":
    main()
