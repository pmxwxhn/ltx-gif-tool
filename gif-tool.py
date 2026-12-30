# -*- coding: utf-8 -*-
"""LTX GIF 动图小工具 — 拖视频/选视频 → 生成 GIF 到可配置输出目录

输出规则（默认）：<程序所在目录>\\动图\\<视频文件名>\\1.gif, 2.gif ...
支持多选视频；每个视频单独建一个以视频文件名（不含扩展名）命名的子文件夹。
实时显示分析/压制进度与日志，不再长时间无任何反馈。
"""
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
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
DEFAULT_OUT_ROOT = os.path.join(HERE, "动图")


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
        self.title("LTX GIF 动图小工具")
        self.geometry("800x940")
        self.minsize(760, 880)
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
        self._build()
        self.after(80, self._pump)

    # ---------------- UI ----------------
    def _build(self):
        frm = tk.Frame(self, bg=BG)
        frm.pack(fill="both", expand=True, padx=18, pady=14)

        tk.Label(frm, text="LTX GIF 动图小工具", font=("Microsoft YaHei UI", 20, "bold"),
                 fg=ACCENT, bg=BG).pack(anchor="w")
        tk.Label(frm, text="拖入或点击选择视频 → 自动按视频名分文件夹输出 GIF",
                 font=("Microsoft YaHei UI", 10), fg=DIM, bg=BG).pack(anchor="w", pady=(2, 10))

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
        btn_row = tk.Frame(frm, bg=BG)
        btn_row.pack(fill="x", pady=(0, 8))
        self._btn(btn_row, "选择视频…", self.select_videos, ACCENT, INK, width=120)
        self._btn(btn_row, "清空列表", self.clear_list, CARD2, TEXT, width=100)
        self.closeup_var = tk.BooleanVar(value=True)
        tk.Checkbutton(btn_row, text="精彩特写（NudeNet 优先）", variable=self.closeup_var,
                       font=("Microsoft YaHei UI", 10), fg=TEXT, bg=BG,
                       selectcolor=CARD, activebackground=BG, activeforeground=TEXT,
                       bd=0, highlightthickness=0).pack(side="left", padx=(14, 0))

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
        out_card = tk.Frame(frm, bg=CARD, highlightbackground=BORDER, highlightthickness=1, height=62)
        out_card.pack(fill="x", pady=(0, 8))
        out_card.pack_propagate(False)
        row_out = tk.Frame(out_card, bg=CARD)
        row_out.pack(fill="x", padx=10, pady=(8, 8))
        tk.Label(row_out, text="输出目录", font=("Microsoft YaHei UI", 11, "bold"),
                 fg=TEXT, bg=CARD).pack(side="left")
        self.outdir_var = tk.StringVar(value=DEFAULT_OUT_ROOT)
        tk.Entry(row_out, textvariable=self.outdir_var, font=("Microsoft YaHei UI", 10),
                 bg=CARD2, fg=TEXT, bd=0, highlightthickness=1, highlightbackground=BORDER,
                 insertbackground=TEXT).pack(side="left", fill="x", expand=True, padx=(10, 8))
        self._btn(row_out, "浏览…", self.browse_outdir, CARD2, TEXT, width=70, height=28).pack(side="left")
        tk.Label(out_card, text="每个视频在输出目录下按文件名建子文件夹存放 GIF（默认：程序目录\\动图\\<视频名>\\）",
                 font=("Microsoft YaHei UI", 9), fg=DIM, bg=CARD).pack(anchor="w", padx=10, pady=(0, 6))

        # 参数区
        opts = tk.Frame(frm, bg=CARD, highlightbackground=BORDER, highlightthickness=1, height=82)
        opts.pack(fill="x", pady=(0, 8))
        opts.pack_propagate(False)
        # 参数变量
        self.count_var = tk.StringVar(value="12")
        self.secs_var = tk.StringVar(value="5")
        self.width_var = tk.StringVar(value="640")
        self.fps_var = tk.StringVar(value="6")
        self.maxmb_var = tk.StringVar(value="4.5")
        row1 = tk.Frame(opts, bg=CARD)
        row1.pack(fill="x", padx=10, pady=(9, 4))
        self._spin(row1, "动图数量", self.count_var, 1, 60, 6)
        self._spin(row1, "单张秒数", self.secs_var, 1, 15, 6)
        self._spin(row1, "宽度 px", self.width_var, 240, 1280, 7, 80)
        self._spin(row1, "FPS", self.fps_var, 2, 20, 6)
        row2 = tk.Frame(opts, bg=CARD)
        row2.pack(fill="x", padx=10, pady=(0, 9))
        self._spin(row2, "单张上限 MB", self.maxmb_var, 1, 20, 6, 0.5)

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
        self.gen_btn = self._btn(action, "生成动图", self.start, ACCENT, INK, width=16, height=34)
        self.gen_btn.pack(side="left", padx=(0, 10))
        self.open_btn = self._btn(action, "打开输出目录", self.open_output, CARD2, TEXT, width=14, height=34)
        self.open_btn.pack(side="left")

        # 运行日志
        log_card = tk.Frame(frm, bg="#050A0C", highlightbackground=BORDER, highlightthickness=1)
        log_card.pack(fill="both")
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

    def _btn(self, parent, text, cmd, bg, fg, width=100, height=32):
        return tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg,
                         activebackground=CARD2 if bg == ACCENT else ACCENT,
                         activeforeground=TEXT if bg == ACCENT else INK,
                         font=("Microsoft YaHei UI", 11, "bold"),
                         width=width, height=height, bd=0, relief="flat", cursor="hand2")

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
                        self.status_var.set("全部完成！" if ok else "部分失败，请看日志")
                        self.progress_var.set(100.0 if ok else self.progress_var.get())
                        self.log_text.insert("end", "[%s] %s\n" % (
                            time.strftime("%H:%M:%S"),
                            "全部完成！" if ok else "部分失败，请看上面的日志"))
                        self.drop_label.configure(text="完成：" + ("全部成功" if ok else "有失败"), fg=ACCENT)
                        if getattr(self, "_selftest", False):
                            outp = os.environ.get("LTX_GIF_SELFTEST_OUT", "")
                            if outp:
                                try:
                                    with open(outp, "w", encoding="utf-8") as f:
                                        f.write("status=" + self.status_var.get() + "\n")
                                        f.write("progress=" + str(self.progress_var.get()) + "\n")
                                        f.write("HERE=" + HERE + "\n")
                                        f.write("FFMPEG=" + FFMPEG + "\n")
                                        f.write("VISION_PY=" + str(closeup.VISION_PY) + "\n")
                                        f.write("NUDE_RUNNER=" + str(closeup.NUDE_RUNNER) + "\n")
                                        f.write("OUTDIR=" + self.outdir_var.get() + "\n")
                                        f.write("LOG--\n" + self.log_text.get("1.0", "end"))
                                except Exception:
                                    pass
                            self.after(300, self.destroy)
                    else:
                        self.log_text.insert("end", "[%s] %s\n" % (time.strftime("%H:%M:%S"), data))
                    self.log_text.see("end")
        except queue.Empty:
            pass
        self.after(80, self._pump)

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
        d = filedialog.askdirectory(title="选择 GIF 输出根目录")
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
        ps1 = find_ps1()
        if not ps1:
            messagebox.showerror("错误", "找不到 extract-gifs.ps1，请把本工具与 extract-gifs.ps1 放同目录")
            return
        if not os.path.isfile(FFMPEG):
            messagebox.showerror("错误", "找不到 ffmpeg.exe: " + FFMPEG)
            return
        try:
            count = max(1, min(60, int(self.count_var.get())))
            secs = max(1, min(15, int(self.secs_var.get())))
            width = max(240, min(1280, int(self.width_var.get())))
            fps = max(2, min(20, int(self.fps_var.get())))
            maxmb = float(self.maxmb_var.get())
        except Exception:
            messagebox.showwarning("提示", "参数不合法，请检查数字")
            return
        out_root = self.outdir_var.get().strip() or DEFAULT_OUT_ROOT
        # 绝对路径本身含盘符冒号，只校验各段名称（去掉盘符和分隔符）
        _tail = re.sub(r'^[A-Za-z]:[\\/]', '', out_root)
        if any(c in _tail for c in ':*?"<>|'):
            messagebox.showwarning("提示", "输出目录含非法字符")
            return
        try:
            os.makedirs(out_root, exist_ok=True)
        except Exception as e:
            messagebox.showerror("错误", "无法创建输出目录: " + str(e))
            return
        self.running = True
        self.gen_btn.configure(text="生成中…", state="disabled")
        self.progress_var.set(0.0)
        self.status_var.set("准备开始…")
        self.log_text.delete("1.0", "end")
        self.log("开始生成：%d 个视频，每个 %d 张 GIF，%ds / %dpx / %d fps / ≤%.1fMB" % (
            len(self.videos), count, secs, width, fps, maxmb))
        self.log("输出根目录: " + out_root)
        t = threading.Thread(target=self._worker,
                             args=(list(self.videos), ps1, count, secs, width, fps, maxmb, out_root,
                                   bool(self.closeup_var.get())),
                             daemon=True)
        t.start()

    def _progress(self, pct, status=None):
        self.q.put(("log", "__PROGRESS__|%.1f|%s" % (max(0, min(100, pct)), status or "")))

    def _worker(self, videos, ps1, count, secs, width, fps, maxmb, out_root, use_closeup):
        ok_all = True
        n = len(videos)
        for idx, video in enumerate(videos):
            vname = safe_name(video)
            out_dir = os.path.join(out_root, vname)
            os.makedirs(out_dir, exist_ok=True)
            base_pct = idx * 100.0 / n
            span = 100.0 / n
            self.q.put(("log", "__STATUS__|[%d/%d] %s — 准备中…" % (idx + 1, n, vname)))
            self.log("=== [%d/%d] %s ===" % (idx + 1, n, os.path.basename(video)))
            self.log("输出目录: " + out_dir)
            self._progress(base_pct + 1, "[%d/%d] %s — 准备中" % (idx + 1, n, vname))

            cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1,
                   "-Video", video, "-Count", str(count), "-GifSecs", str(secs),
                   "-GifWidth", str(width), "-Fps", str(fps), "-MaxMB", str(maxmb),
                   "-OutDir", out_dir, "-Ffmpeg", FFMPEG]

            if use_closeup:
                try:
                    import json, tempfile, hashlib
                    cache_dir = os.path.join(tempfile.gettempdir(), "ltx_gif_tool_cache")
                    os.makedirs(cache_dir, exist_ok=True)
                    key = hashlib.md5((video + "|" + str(count)).encode("utf-8")).hexdigest()[:12]
                    cache = os.path.join(cache_dir, key + ".json")
                    c = {}
                    try:
                        with open(cache, "r", encoding="utf-8") as f:
                            c = json.load(f)
                    except Exception:
                        pass
                    cands = c.get("cands") or None
                    times = c.get("times")
                    if not cands:
                        self.log("正在分析画面挑选精彩特写（首次约 1-5 分钟，进度见下方）…")
                        cands = closeup.analyze(video, log=self.log)
                    cands = closeup.ensure_vision(video, cands, log=self.log)
                    if not times:
                        picks = closeup.pick_highlight(cands, count, log=self.log)
                        times = ",".join("%.1f" % p[0] for p in picks)
                    if times:
                        cmd += ["-Times", times]
                        try:
                            with open(cache, "w", encoding="utf-8") as f:
                                json.dump({"cands": cands, "times": times}, f)
                        except Exception:
                            pass
                    else:
                        self.log("精彩特写无结果，退回均匀抽帧")
                except Exception as e:
                    self.log("精彩特写分析失败(%s)，退回均匀抽帧" % e)
            self._progress(base_pct + span * 0.45, "[%d/%d] %s — 选帧完成，开始压制 GIF" % (idx + 1, n, vname))

            # 旧 GIF 备份
            try:
                olds = [f for f in os.listdir(out_dir) if f.lower().endswith(".gif")]
                if olds:
                    bak = os.path.join(out_dir, "_old")
                    os.makedirs(bak, exist_ok=True)
                    for f in olds:
                        try:
                            shutil.move(os.path.join(out_dir, f), os.path.join(bak, f))
                        except Exception:
                            pass
                    self.log("旧 GIF 已备份到 _old（%d 个）" % len(olds))
            except Exception:
                pass

            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="gbk", errors="replace",
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            made = 0
            for line in iter(proc.stdout.readline, ""):
                s = line.rstrip()
                if not s:
                    continue
                self.log("  " + s)
                m = re.search(r"\bGIF\s+(\d+)/(\d+)", s)
                if m:
                    done_i, total_i = int(m.group(1)), int(m.group(2))
                    made = done_i
                    pct = base_pct + span * (0.45 + 0.52 * done_i / max(1, total_i))
                    self._progress(pct, "[%d/%d] %s — 压制 GIF %d/%d" % (idx + 1, n, vname, done_i, total_i))
            proc.wait()
            ok = proc.returncode == 0
            if ok:
                try:
                    for f in os.listdir(out_dir):
                        if "_watermark" in f.lower() and f.lower().endswith((".jpg", ".jpeg", ".png")):
                            os.remove(os.path.join(out_dir, f))
                except Exception:
                    pass
                ng = len([f for f in os.listdir(out_dir) if f.lower().endswith(".gif")])
                self.log("完成：%d 张 GIF → %s" % (ng, out_dir))
                self._progress(base_pct + span, "[%d/%d] %s — 完成 %d 张" % (idx + 1, n, vname, ng))
            else:
                ok_all = False
                self.log("失败 rc=%d: %s" % (proc.returncode, os.path.basename(video)))
                self._progress(base_pct + span, "[%d/%d] %s — 失败" % (idx + 1, n, vname))
        self.q.put(("log", "__DONE__|" + ("OK" if ok_all else "FAIL")))
        self.running = False
        self.after(0, lambda: self.gen_btn.configure(text="生成动图", state="normal"))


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
        app.secs_var.set("2")
        app.closeup_var.set(os.environ.get("LTX_GIF_SELFTEST_CLOSEUP") == "1")
        app.after(500, app.start)
        app.mainloop()
        return
    app.mainloop()


if __name__ == "__main__":
    main()
