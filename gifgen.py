# -*- coding: utf-8 -*-
"""LTX GIF 小工具 v1.2 生成引擎。

纯标准库：并行抽缩略图、并行压制 GIF（逐张自动降档控制体积）、
并行导出原分辨率静态帧、解析手动时间点/区间。
"""
import concurrent.futures
import os
import re
import shutil
import subprocess
import time

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def fmt_time(sec):
    try:
        s = int(max(0.0, float(sec)))
    except Exception:
        s = 0
    return "%02d:%02d:%02d" % (s // 3600, (s % 3600) // 60, s % 60)


def _parse_clock(tok):
    parts = tok.strip().split(":")
    if len(parts) > 3 or len(parts) == 0:
        raise ValueError("时间格式不对: %s" % tok)
    try:
        vals = [float(p) for p in parts]
    except Exception:
        raise ValueError("时间格式不对: %s" % tok)
    if any(v < 0 or v != v or v == float("inf") for v in vals):
        raise ValueError("时间格式不对: %s" % tok)
    if len(vals) == 1:
        return vals[0]
    if len(vals) == 2:
        return vals[0] * 60.0 + vals[1]
    return vals[0] * 3600.0 + vals[1] * 60.0 + vals[2]


def parse_manual_times(text, duration=0.0):
    """解析手动时间文本。

    支持：12:34、1:02:03、754（秒）、754.5；区间 12:34-12:39（也支持 ~ ～ —）。
    多个时间点用逗号、分号、空格或换行分隔。
    返回 [{"t": 中心点, "start": None/起点, "end": None/终点, "label": ...}, ...]（按时间升序）。
    区间长度 0.5~30 秒；静态帧取区间中点，GIF 按区间起止截取。
    """
    s = (text or "").replace("，", ",").replace("；", ",").replace(";", ",")
    s = s.replace("\r", ",").replace("\n", ",")
    s = re.sub(r"\s*[-~～—–]\s*", "-", s)
    tokens = [t for t in re.split(r"[,\s]+", s.strip()) if t]
    if not tokens:
        raise ValueError("请填写时间点，例如 12:34, 15:20-15:26")
    out = []
    for tok in tokens:
        if tok.count("-") > 1:
            raise ValueError("区间格式不对: %s（应写成 12:34-12:39）" % tok)
        if "-" in tok:
            a, b = tok.split("-", 1)
            start = _parse_clock(a)
            end = _parse_clock(b)
            if end <= start:
                raise ValueError("区间结束必须大于开始: %s" % tok)
            if end - start < 0.5:
                raise ValueError("区间太短（至少 0.5 秒）: %s" % tok)
            if end - start > 30.0:
                raise ValueError("区间最长 30 秒: %s" % tok)
            if duration and duration > 0 and end > duration + 0.5:
                raise ValueError("区间 %s 超出视频时长 %s" % (tok, fmt_time(duration)))
            out.append({"t": (start + end) / 2.0, "start": start, "end": end,
                        "label": "%s-%s" % (fmt_time(start), fmt_time(end))})
        else:
            t = _parse_clock(tok)
            if duration and duration > 0 and t > duration + 0.5:
                raise ValueError("时间 %s 超出视频时长 %s" % (tok, fmt_time(duration)))
            out.append({"t": t, "start": None, "end": None, "label": fmt_time(t)})
    out.sort(key=lambda e: (e["t"], e["start"] if e["start"] is not None else -1.0))
    return out


def center_start(t, secs, duration=0.0, lead=0.4):
    """把命中点 t 放在 GIF 前 40% 位置，返回 GIF 起始秒；尽量不越过片尾。"""
    s = float(t) - float(secs) * lead
    if duration and duration > secs:
        s = min(s, float(duration) - float(secs) - 0.05)
    return max(0.0, s)


def _workers(n_jobs, cap=4):
    cpu = os.cpu_count() or 4
    base = max(1, cpu // 2 if cpu >= 8 else cpu)
    return max(1, min(cap, base, n_jobs))


def extract_thumbnails(ffmpeg, video, times, out_dir, width=192, max_workers=6, timeout=90):
    """并行从视频抽小图（用于候选预览）。返回与 times 等长的路径列表，失败项为 None。"""
    os.makedirs(out_dir, exist_ok=True)

    def one(item):
        i, t = item
        fp = os.path.join(out_dir, "thumb_%03d.jpg" % i)
        cmd = [ffmpeg, "-y", "-v", "error", "-nostdin", "-ss", "%.3f" % float(t),
               "-i", video, "-frames:v", "1", "-vf", "scale=%d:-2" % int(width),
               "-q:v", "5", "-an", fp]
        try:
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=timeout, creationflags=CREATE_NO_WINDOW)
        except Exception:
            pass
        if os.path.isfile(fp) and os.path.getsize(fp) > 0:
            return fp
        return None

    jobs = list(enumerate(times))
    if not jobs:
        return []
    result = [None] * len(jobs)
    workers = max(1, min(int(max_workers), len(jobs)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(one, j): j[0] for j in jobs}
        for fut in concurrent.futures.as_completed(futs):
            i = futs[fut]
            try:
                result[i] = fut.result()
            except Exception:
                result[i] = None
    return result


def adaptive_levels(width, secs, fps, colors=96):
    """按原 extract-gifs.ps1 v3 的降档思路生成候选档位，但宽度/FPS/时长不会超过用户设置。"""
    width = int(width)
    fps = int(fps)
    secs = float(secs)
    if secs <= 5.0:
        durs = [secs, secs - 1.0, secs - 1.0, secs - 1.0, secs - 2.0]
    else:
        durs = [secs, secs * 0.8, secs * 0.65, secs * 0.5, secs * 0.4]
    durs = [min(secs, max(0.5, round(float(d), 1))) for d in durs]
    widths = [width, width, width, min(width, 480), min(width, 480)]
    fpss = [fps, min(fps, 5), min(fps, 4), min(fps, 4), min(fps, 3)]
    colss = [colors, colors, 64, 64, 64]
    out = []
    seen = set()
    for w, d, f, c in zip(widths, durs, fpss, colss):
        key = (int(w), float(d), int(f), int(c))
        if key not in seen:
            seen.add(key)
            out.append({"w": int(w), "sec": float(d), "fps": int(f), "colors": int(c)})
    return out


def _encode_one_gif(ffmpeg, video, job, width, fps, max_mb, threads=2):
    out = job["out"]
    start = float(job["start"])
    base_secs = float(job["secs"])
    last_mb = 0.0
    last_err = ""
    levels = adaptive_levels(width, base_secs, fps)
    for lvl_idx, lv in enumerate(levels):
        vf = ("fps=%d,scale=%d:-1:flags=lanczos,split[a][b];"
              "[a]palettegen=max_colors=%d[p];[b][p]paletteuse=dither=bayer") % (
                  lv["fps"], lv["w"], lv["colors"])
        try:
            if os.path.isfile(out):
                os.remove(out)
        except Exception:
            pass
        cmd = [ffmpeg, "-y", "-v", "error", "-nostdin", "-ss", "%.3f" % start,
               "-t", "%.3f" % lv["sec"], "-i", video, "-an", "-threads", str(threads),
               "-vf", vf, "-loop", "0", out]
        try:
            rr = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                timeout=600, creationflags=CREATE_NO_WINDOW)
            if rr.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) == 0:
                last_err = (rr.stderr or b"").decode("utf-8", "replace").strip()[-200:]
                continue
        except Exception as e:
            last_err = str(e)
            continue
        mb = os.path.getsize(out) / (1024.0 * 1024.0)
        last_mb = mb
        if mb <= max_mb + 1e-6:
            return {"ok": True, "over": False, "index": job["index"], "name": job["name"],
                    "start": start, "mb": mb, "lvl": lvl_idx, "level": lv, "err": ""}
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return {"ok": True, "over": True, "index": job["index"], "name": job["name"],
                "start": start, "mb": last_mb, "lvl": len(levels) - 1,
                "level": levels[-1], "err": last_err}
    return {"ok": False, "over": False, "index": job["index"], "name": job["name"],
            "start": start, "mb": 0.0, "lvl": -1, "level": None, "err": last_err}


def make_gifs(ffmpeg, video, jobs, width, fps, max_mb, log=None, progress=None,
              max_workers=None, threads=2):
    """并行压制 jobs（按 index/name 输出 1.gif…）。jobs 每项:
    {"index": 1, "name": "1.gif", "out": 路径, "start": 秒, "secs": 秒}
    每张 GIF 超过 max_mb 自动降档重试（最多 5 档）。返回结果列表（按 index 升序）。
    """
    total = len(jobs)
    if total == 0:
        return []
    workers = int(max_workers) if max_workers else _workers(total, cap=4)
    results = []

    def one(job):
        return _encode_one_gif(ffmpeg, video, job, width, fps, max_mb, threads=threads)

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(one, j) for j in jobs]
        for fut in concurrent.futures.as_completed(futs):
            try:
                r = fut.result()
            except Exception as e:
                r = {"ok": False, "over": False, "index": -1, "name": "", "start": 0.0,
                     "mb": 0.0, "lvl": -1, "level": None, "err": str(e)}
            results.append(r)
            if log:
                if r["ok"]:
                    lv = r["level"]
                    line = "  GIF %d/%d %s @%.2fs %.2fMB lvl%d (%dw/%dfps/%ss/%dc)" % (
                        r["index"], total, r["name"], r["start"], r["mb"], r["lvl"],
                        lv["w"], lv["fps"], ("%g" % lv["sec"]), lv["colors"])
                    if r["over"]:
                        line += " WARN still > %.1fMB" % max_mb
                    log(line)
                else:
                    log("  GIF %d/%d %s 失败: %s" % (r["index"], total, r["name"], r.get("err", "")))
            if progress:
                progress(len(results), total, r)
    results.sort(key=lambda r: r["index"])
    return results


def make_frames(ffmpeg, video, jobs, log=None, progress=None, max_workers=4):
    """并行导出静态帧 jobs 每项: {"index": i, "t": 秒, "out": 路径, "name": "fanartN.jpg"}。
    原分辨率 JPG，质量 q=2（与 v1.1 一致）。返回结果列表（按 index 升序）。
    """
    total = len(jobs)
    if total == 0:
        return []
    workers = int(max_workers) if max_workers else _workers(total, cap=6)

    def one(job):
        out = job["out"]
        cmd = [ffmpeg, "-y", "-v", "error", "-nostdin", "-ss", "%.3f" % float(job["t"]),
               "-i", video, "-frames:v", "1", "-an", "-q:v", "2", out]
        try:
            rr = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                timeout=240, creationflags=CREATE_NO_WINDOW)
            if rr.returncode == 0 and os.path.isfile(out) and os.path.getsize(out) > 0:
                return {"ok": True, "index": job["index"], "name": job["name"], "t": float(job["t"]),
                        "err": ""}
            err = (rr.stderr or b"").decode("utf-8", "replace").strip()[-160:]
            return {"ok": False, "index": job["index"], "name": job["name"],
                    "t": float(job["t"]), "err": err}
        except Exception as e:
            return {"ok": False, "index": job["index"], "name": job["name"],
                    "t": float(job["t"]), "err": str(e)}

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(one, j) for j in jobs]
        for fut in concurrent.futures.as_completed(futs):
            try:
                r = fut.result()
            except Exception as e:
                r = {"ok": False, "index": -1, "name": "", "t": 0.0, "err": str(e)}
            results.append(r)
            if log and not r["ok"]:
                log("  %s 失败 @%.1fs %s" % (r["name"], r["t"], r["err"]))
            if progress:
                progress(len(results), total, r)
    results.sort(key=lambda r: r["index"])
    return results
