# -*- coding: utf-8 -*-
"""按画面特征挑选「精彩特写」时间点（纯 PIL，不依赖外部模型）。

策略 v2（精彩特写）：
  1. 全片每 5 秒抽一帧，逐帧打分（中心肤色 / 整体肤色 / 纹理, 过暗惩罚）
  2. 相邻候选帧之间算「动作强度」（中心区域的灰度差）——代表该时段有没有动作
  3. 精彩分 = 特写分 + 0.9 × 动作强度（按 P90 归一化）
  4. 按精彩分从高到低全局挑，任意两张至少间隔 min_gap 秒（默认 20 秒）
     —— 不再按时间段平均分配：精彩镜头扎堆的「重点区域」会选多张，
        平淡时段可能一张都不选
  5. 支持 exclude_times（「重新生成一批」：避开上一批选过的点附近 ±20 秒）

analyze() 只做全片分析，返回全部候选；pick_highlight() 从候选里挑；
find_times() = analyze + pick。
候选元组：(t, hl, q, skin, center, tex, motion)

v4（2026-12-31 提速）：
  screen_climax()  快速粗筛：先整条音轨 0.1 秒包络做 1 秒网格音频打分，
                   只取前 30 个候选，再对这些候选并行抽帧做画面特写 + 局部动作，
                   合成「高潮分」；不再全片逐帧打分 + 全片 1 秒动作曲线。
  pick_climax()    按高潮分（可以叠加 NudeNet 私密部位加分）挑帧。
  analyze()        抽帧改为多进程并行、_score() 改用 PIL C 算子（结果不变）。
  这是音频+画面的启发式评分（喘息/喊叫的响度/音高变化 + 动作强度 + 特写），
  不是训练出来的语义模型。
"""
import os
import shutil
import subprocess
import tempfile
import time

# 可移植化：环境变量 LTX_FFMPEG / LTX_FFPROBE 优先（actions 运行时按配置设置），否则回退本机默认
FFMPEG = os.environ.get("LTX_FFMPEG") or r"C:\\ffmpeg\\bin\\ffmpeg.exe"
FFPROBE = os.environ.get("LTX_FFPROBE") or r"C:\\ffmpeg\\bin\\ffprobe.exe"

def set_ffmpeg(ffmpeg=None, ffprobe=None):
    """运行时按配置覆盖 ffmpeg/ffprobe 路径（可移植：不依赖 C:\ffmpeg）"""
    global FFMPEG, FFPROBE
    if ffmpeg: FFMPEG = ffmpeg
    if ffprobe: FFPROBE = ffprobe

MOTION_WEIGHT = 0.9       # 动作强度加成权重
MOTION_SIZE = (48, 27)    # 算动作强度时缩到的灰度尺寸


def _duration(video):
    try:
        out = subprocess.run(
            [FFPROBE, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", video],
            capture_output=True, text=True, timeout=60,
            creationflags=0x08000000,
        ).stdout.strip()
        return float(out)
    except Exception:
        return 0.0


def _score(img):
    """返回 (score, skin_ratio, center_ratio, texture, dark_ratio)"""
    # v4 提速：改用 PIL 内置 C 算子（point / ImageChops / ImageStat），不再逐像素跑 Python 循环，
    # 结果与之前的逐像素公式一致（中心区域、肤色阈值、暗部、边缘纹理定义相同）。
    from PIL import ImageChops, ImageFilter, ImageStat

    w, h = img.size
    ycbcr = img.convert("YCbCr")
    Y, Cb, Cr = ycbcr.split()
    mask = ImageChops.darker(
        Cb.point(lambda v: 255 if 77 <= v <= 127 else 0),
        Cr.point(lambda v: 255 if 133 <= v <= 173 else 0))
    mask = ImageChops.darker(mask, Y.point(lambda v: 255 if 50 <= v <= 245 else 0))
    n = max(1, w * h)
    skin_ratio = ImageStat.Stat(mask).mean[0] / 255.0
    x0, x1 = int(w * 0.25), int(w * 0.75)
    y0, y1 = int(h * 0.20), int(h * 0.80)
    box = (x0, y0, x1 + 1, y1 + 1)
    center_ratio = ImageStat.Stat(mask.crop(box)).mean[0] / 255.0
    dark_ratio = ImageStat.Stat(Y.point(lambda v: 255 if v < 35 else 0)).mean[0] / 255.0

    # 纹理：边缘强度均值（纯色背景接近 0，真实特写有皮肤/毛发细节）
    edge = img.convert("L").filter(ImageFilter.FIND_EDGES)
    texture = ImageStat.Stat(edge.crop(box)).mean[0] / 255.0

    # 更偏"大面积皮肤"的下半身特写：中心/整体肤色权重提高；
    # 肤色占比不足的帧（多为人像/上半身/场景）大幅降分。
    score = center_ratio * 1.6 + skin_ratio * 1.2 + min(texture * 3.0, 1.0) * 0.3 - dark_ratio * 1.2
    if center_ratio < 0.85 or skin_ratio < 0.75:
        score -= 1.2
    if texture < 0.04:
        score -= 0.8
    return score, skin_ratio, center_ratio, texture, dark_ratio


def analyze(video, log=None, sample_sec=5.0, work_dir=None):
    """全片抽候选帧并打分。返回 [(t, hl, q, skin, center, tex, motion), ...] 按时间升序。"""
    dur = _duration(video)
    if dur <= 0:
        if log: log("特写选帧: 读不到时长，退回均匀分布")
        return []
    tmp = work_dir or tempfile.mkdtemp(prefix="ltxclose_")
    os.makedirs(tmp, exist_ok=True)
    try:
        # v4 提速：按时间点并行抽帧（-ss 快速跳转），时间点与旧版一致（(i+0.5)*sample_sec）
        import concurrent.futures
        times = []
        k = 0
        while True:
            tv = (k + 0.5) * sample_sec
            if tv >= dur:
                break
            times.append(tv)
            k += 1
        if not times:
            return []

        def _extract(item):
            idx, tv = item
            fp = os.path.join(tmp, "%06d.jpg" % idx)
            try:
                subprocess.run(
                    [FFMPEG, "-y", "-v", "error", "-nostdin", "-ss", "%.3f" % tv, "-i", video,
                     "-frames:v", "1", "-vf", "scale=128:-2", "-q:v", "6", "-an", fp],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
                    creationflags=0x08000000)
            except Exception:
                pass
            return idx, (fp if (os.path.isfile(fp) and os.path.getsize(fp) > 0) else None)

        files = []
        workers = min(8, max(1, (os.cpu_count() or 4)), len(times))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            for idx, fp in ex.map(_extract, list(enumerate(times))):
                if fp:
                    files.append((idx, fp))
        if log: log("精彩选帧: 候选 %d 张（每 %.0f 秒一张）" % (len(files), sample_sec))
        from PIL import Image
        scored = []
        total = len(files)
        last_pct = -1
        smalls = []
        for k, (idx, fp) in enumerate(files):
            pct = int((k + 1) * 100 / max(1, total))
            if log and (pct >= last_pct + 10 or pct == 100 or k == 0):
                last_pct = pct
                log("精彩选帧分析进度: %d/%d (%d%%)" % (k + 1, total, pct))
            try:
                with Image.open(fp) as im:
                    im2 = im.convert("RGB")
                    s, skin, center, tex, dark = _score(im2)
                    g = im2.convert("L").resize(MOTION_SIZE)
                    smalls.append(g.tobytes())
                scored.append((times[idx], s, skin, center, tex))
            except Exception:
                continue
        if not scored:
            return []

        # ---- 动作强度：相邻候选帧中心区域的灰度差 ----
        n = min(len(smalls), len(scored))
        motion = [0.0] * n
        for i in range(1, n):
            a, b = smalls[i - 1], smalls[i]
            d = sum(abs(x - y) for x, y in zip(a, b)) / max(1, len(a)) / 255.0
            if d > motion[i - 1]: motion[i - 1] = d
            if d > motion[i]: motion[i] = d
        ms = sorted(motion)
        p90 = ms[int(len(ms) * 0.90)] if ms else 0.0
        norm = [(min(1.0, m / p90) if p90 > 0 else 0.0) for m in motion]
        hl = [scored[i][1] + MOTION_WEIGHT * norm[i] for i in range(n)]
        return [(scored[i][0], hl[i], scored[i][1], scored[i][2], scored[i][3], scored[i][4], norm[i])
                for i in range(n)]
    finally:
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


def pick_highlight(cands, count, min_gap=20.0, exclude_times=None, exclude_radius=20.0, log=None):
    """从候选里挑 count 张。

    cands 每条: (t, hl, q, skin, center, tex, motion, female, female_area, anus, anus_area, male, male_area)
    优先按「女性生殖器/肛门 EXPOSED」检测分数 × 面积 排序；不够再用男性生殖器；再不够才回到原精彩分。
    """
    if not cands:
        return []
    qmax = max(c[2] for c in cands)
    qfloor = max(1.8, 0.75 * qmax)

    pool = cands
    if exclude_times:
        pool = [c for c in cands if all(abs(c[0] - e) > exclude_radius for e in exclude_times)]
        if log: log("  换一批：排除上批点 ±%.0f 秒内候选，剩 %d/%d 张" % (exclude_radius, len(pool), len(cands)))
        if not pool:
            return []

    def _G(c, i):
        return (c[i] if len(c) > i and c[i] else 0.0)

    def _vf(c):
        # 女性生殖器 / 肛门，取分数高的那个（面积随对应）
        fs, fa = _G(c, 7), _G(c, 8)
        as_, aa = _G(c, 9), _G(c, 10)
        return (as_, aa) if as_ > fs else (fs, fa)

    def _vm(c):
        return _G(c, 11), _G(c, 12)

    def _pick(items, gap, picked):
        for c in items:
            if len(picked) >= count:
                break
            if all(abs(c[0] - g[0]) >= gap for g in picked):
                picked.append(c)

    picked = []
    # 1) 女性私密部位（生殖器/肛门）
    vpool = [c for c in pool if _vf(c)[0] >= NN_MIN_SCORE]
    if vpool:
        vpool.sort(key=lambda c: _vf(c)[0] * (0.5 + min(1.0, _vf(c)[1] * 10.0)), reverse=True)
        _pick(vpool, min_gap, picked)
        if len(picked) < count:
            for gap in (min_gap * 0.6, min_gap * 0.3, 5.0):
                got = []
                _pick(vpool, gap, got)
                if len(got) > len(picked):
                    picked = got
                if len(picked) >= count:
                    break
    # 2) 男性生殖器（也是私密部位，但优先级低）
    if len(picked) < count:
        mpool = [c for c in pool if _vm(c)[0] >= NN_MIN_SCORE and c not in picked]
        mpool.sort(key=lambda c: _vm(c)[0] * (0.5 + min(1.0, _vm(c)[1] * 10.0)), reverse=True)
        _pick(mpool, min_gap, picked)
        if len(picked) < count:
            for gap in (min_gap * 0.6, min_gap * 0.3, 5.0):
                got = list(picked)
                _pick(mpool, gap, got)
                if len(got) > len(picked):
                    picked = got
                if len(picked) >= count:
                    break
    # 3) 回到原精彩分（特写+动作）
    if len(picked) < count:
        order = sorted(pool, key=lambda c: c[1], reverse=True)
        qualified = [c for c in order if c[2] >= qfloor]
        for gap in (min_gap, min_gap * 0.6, min_gap * 0.3, 5.0):
            _pick(qualified, gap, picked)
            if len(picked) >= count:
                break
    if len(picked) < count:
        order = sorted(pool, key=lambda c: c[1], reverse=True)
        for gap in (min_gap, min_gap * 0.5, 5.0):
            _pick(order, gap, picked)
            if len(picked) >= count:
                break

    picked = picked[:count]
    picked.sort(key=lambda c: c[0])
    if log:
        nf = sum(1 for c in pool if _vf(c)[0] >= NN_MIN_SCORE)
        nm = sum(1 for c in pool if _vm(c)[0] >= NN_MIN_SCORE and _vf(c)[0] < NN_MIN_SCORE)
        log("  女性私密部位检出 %d 张 / 男性 %d 张（NudeNet≥%.2f）" % (nf, nm, NN_MIN_SCORE))
        for c in picked:
            f, fa = _vf(c)
            m, ma = _vm(c)
            log("  选中 %s  女阴=%.2f(%.1f%%) 男器=%.2f 精彩=%.2f 特写=%.2f 动作=%.0f%%" % (
                _fmt(c[0]), f, fa * 100, m, c[1], c[2], c[6] * 100))
    return picked


def find_times(video, count, log=None, sample_sec=5.0, min_gap=20.0, work_dir=None, exclude_times=None):
    cands = analyze(video, log=log, sample_sec=sample_sec, work_dir=work_dir)
    if not cands:
        return []
    cands = ensure_vision(video, cands, log=log)
    return pick_highlight(cands, count, min_gap=min_gap, exclude_times=exclude_times, log=log)


def _fmt(sec):
    sec = int(sec)
    return "%02d:%02d:%02d" % (sec // 3600, (sec % 3600) // 60, sec % 60)


# ---------------- NudeNet 私密部位检测（vision-venv 子进程） ----------------
# vision venv：优先环境变量 LTX_VISION_PY，其次程序目录旁 vision-venv，最后回退本机旧路径
def _vision_py():
    import sys as _sys
    if os.environ.get("LTX_VISION_PY"):
        return os.environ["LTX_VISION_PY"]
    base = os.path.dirname(os.path.abspath(_sys.executable)) if getattr(_sys, "frozen", False) else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for cand in (os.path.join(base, "vision-venv", "Scripts", "python.exe"),
                 os.path.join(base, "ltx", "vision-venv", "Scripts", "python.exe"),
                 os.path.join(os.path.dirname(os.path.abspath(__file__)), "vision-venv", "Scripts", "python.exe")):
        if os.path.exists(cand):
            return cand
    return os.path.join(base, "vision-venv", "Scripts", "python.exe")

VISION_PY = _vision_py()
def _nude_runner_path():
    import sys as _sys
    cands = []
    try:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "nude_runner.py"))
    except Exception:
        pass
    # 冻结 exe 里 __file__ 在 _MEI 临时目录：先找 exe 所在目录（发布版），再找源码目录
    if getattr(_sys, "frozen", False):
        cands.append(os.path.join(os.path.dirname(_sys.executable), "nude_runner.py"))
    for p in cands:
        if os.path.exists(p):
            return p
    return cands[0]


NUDE_RUNNER = _nude_runner_path()
NN_TOPK = 300          # 对精彩分 top K 的候选帧跑 NudeNet
NN_MIN_SCORE = 0.15    # 低于此置信度不算检出


def vision_available():
    return os.path.exists(VISION_PY) and os.path.exists(NUDE_RUNNER)


def vision_rerank(video, cands, log=None, top_k=None, work_dir=None):
    """对 cands 里精彩分 top_k 的候选抽 640 宽帧，喂 NudeNet，追加 gen / garea 两个字段。

    返回新的候选列表（每条 = 原有 7 字段 + [gen_score, gen_area_ratio]）。
    """
    import json
    top_k = top_k or NN_TOPK
    out = [list(x) for x in cands]
    for x in out:
        while len(x) < 15:
            x.append(0.0)
    if not vision_available():
        if log: log("  NudeNet 环境不可用，跳过私密部位检测")
        return out
    order = sorted(range(len(out)), key=lambda i: out[i][1], reverse=True)[:top_k]
    tmp = work_dir or tempfile.mkdtemp(prefix="ltxnn_")
    os.makedirs(tmp, exist_ok=True)
    try:
        import concurrent.futures

        def _extract(i):
            fp = os.path.join(tmp, "%05d.jpg" % i)
            try:
                subprocess.run(
                    [FFMPEG, "-y", "-v", "error", "-ss", str(out[i][0]), "-i", video,
                     "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "3", fp],
                    timeout=120, creationflags=0x08000000)
                if os.path.exists(fp):
                    return i, fp
            except Exception:
                pass
            return i, None

        got = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            for i, fp in ex.map(_extract, order):
                if fp:
                    got[i] = fp
        seq = [i for i in order if i in got]
        man = os.path.join(tmp, "manifest.json")
        with open(man, "w", encoding="utf-8") as f:
            json.dump([got[i] for i in seq], f)
        rr = subprocess.run([VISION_PY, NUDE_RUNNER, man], capture_output=True, text=True,
                            timeout=1800, creationflags=0x08000000)
        lines = [l for l in rr.stdout.strip().splitlines() if l.strip().startswith("[")]
        if not lines:
            if log: log("  NudeNet 没有输出（%s）" % (rr.stderr[-200:] if rr.stderr else ""))
            return out
        data = json.loads(lines[-1])
        for j, i in enumerate(seq):
            if j < len(data):
                d = data[j]
                # 7=female score,8=female area,9=anus score,10=anus area,11=male score,12=male area
                for k in range(min(6, len(d))):
                    out[i][7 + k] = float(d[k] or 0)
        nf = sum(1 for x in out if max(x[7], x[9]) >= NN_MIN_SCORE)
        nm = sum(1 for x in out if x[11] >= NN_MIN_SCORE and max(x[7], x[9]) < NN_MIN_SCORE)
        if log: log("  NudeNet: 女性私密部位检出 %d 张，仅男性生殖器 %d 张（≥%.2f）" % (nf, nm, NN_MIN_SCORE))
        return out
    except Exception as e:
        if log: log("  NudeNet 检测失败: %s" % e)
        return out
    finally:
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


def ensure_vision(video, cands, log=None, top_k=None):
    """缓存里的候选没有分类型 gen 字段（len<15）时补跑一次 NudeNet。"""
    if not cands:
        return cands
    if all(len(x) >= 15 for x in cands):
        return cands
    return vision_rerank(video, cands, log=log, top_k=top_k)


# ============================================================================
# 高潮片段识别（音频 + 动作启发式，v1 2026-12-31）
#
# 候选在原有 15 个字段（0..14）后追加：
#   15 高潮分(0~1)      16 音频 RMS 均值(dB)      17 音高近似均值(Hz, 过零率)
#   18 音高近似标准差    19 音高变化(相邻差均值)   20 有声帧占比
#   21 1 秒帧差动作均值  22 动作标准差              23 是否有音频(1/0)
# ============================================================================

CLIMAX_SCORE = 15
CLIMAX_RMS = 16
CLIMAX_PITCH = 17
CLIMAX_PITCH_STD = 18
CLIMAX_PITCH_JIT = 19
CLIMAX_VOICED = 20
CLIMAX_MOTION = 21
CLIMAX_MOTION_STD = 22
CLIMAX_HAS_AUDIO = 23
CLIMAX_LEN = 24


def _climax_pad(cands, n=15):
    out = []
    for c in cands:
        x = list(c)
        while len(x) < n:
            x.append(0.0)
        out.append(x)
    return out


def _pct_ranks(values):
    """百分位秩（0~1）；相同值取平均名次，避免给并列项乱排序。"""
    n = len(values)
    if n <= 0:
        return []
    order = sorted(range(n), key=lambda i: (values[i], i))
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        r = (i + j) / 2.0 + 0.5
        for k in range(i, j + 1):
            ranks[order[k]] = r / n
        i = j + 1
    return ranks


def _to_db(raw):
    """把 astats 输出转成 dB 数值；-inf / 非法值当作静音 -90dB。"""
    try:
        v = float(raw.split(b"=", 1)[1])
    except Exception:
        return -90.0
    if v != v or v == float("-inf"):
        return -90.0
    if v == float("inf"):
        return 0.0
    return max(-90.0, min(0.0, v))


def _audio_envelope(video, log=None, timeout=3600):
    """ffmpeg astats 取全片音频 0.1 秒粒度的 RMS / 峰值 / 过零率（音高近似）。

    先用 aresample=48000 统一采样率，asetnsamples=4800 让每帧正好 0.1 秒；
    astats 只算需要的 Overall RMS_level/Peak_level + 每声道 Zero_crossings_rate，
    再用 ametadata=print:file=- 打到 stdout（每帧 5 行，2 小时视频也能流式读完）。
    """
    af = ("aresample=48000,asetnsamples=n=4800:p=0,astats=metadata=1:reset=1:"
          "measure_overall=RMS_level+Peak_level:measure_perchannel=Zero_crossings_rate,"
          "ametadata=mode=print:file=-")
    cmd = [FFMPEG, "-hide_banner", "-nostats", "-i", video, "-vn", "-sn",
           "-af", af, "-f", "null", "-"]
    rms, peak, zcr = [], [], []
    t0 = time.time()
    cur = None
    proc = None
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for raw in proc.stdout:
            if time.time() - t0 > timeout:
                proc.kill()
                break
            if raw.startswith(b"frame:"):
                if cur is not None and cur["rms"] is not None:
                    rms.append(cur["rms"])
                    peak.append(cur["peak"])
                    zs = cur["z"]
                    zcr.append(sum(zs) / len(zs) if zs else 0.0)
                cur = {"rms": None, "peak": -90.0, "z": []}
            elif cur is not None and b"Overall.RMS_level=" in raw:
                cur["rms"] = _to_db(raw)
            elif cur is not None and b"Overall.Peak_level=" in raw:
                cur["peak"] = _to_db(raw)
            elif cur is not None and b".Zero_crossings_rate=" in raw:
                try:
                    v = float(raw.split(b"=", 1)[1])
                    if v == v and abs(v) != float("inf"):
                        cur["z"].append(v)
                except Exception:
                    pass
        if cur is not None and cur["rms"] is not None:
            rms.append(cur["rms"])
            peak.append(cur["peak"])
            zs = cur["z"]
            zcr.append(sum(zs) / len(zs) if zs else 0.0)
    except Exception as e:
        if log:
            log("高潮音频分析失败: %s" % e)
        return None
    finally:
        if proc is not None:
            try:
                proc.stdout.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
    if not rms:
        if log:
            log("高潮音频分析: 没读到音频数据（可能没有音轨）")
        return None
    return {"rms": rms, "peak": peak, "zcr": zcr}


def _motion_curve(video, log=None, timeout=1800):
    """每 1 秒一张 32x18 灰度图，返回相邻帧的平均绝对差（0~1）列表。"""
    w, h = 32, 18
    cmd = [FFMPEG, "-v", "error", "-i", video, "-an", "-sn",
           "-vf", "fps=1,scale=%d:%d,format=gray" % (w, h), "-f", "rawvideo", "-"]
    try:
        rr = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        if log:
            log("高潮动作分析失败: %s" % e)
        return []
    buf = rr.stdout or b""
    fs = w * h
    n = len(buf) // fs
    if n < 2:
        return []
    diffs = []
    prev = buf[:fs]
    for i in range(1, n):
        cur = buf[i * fs:(i + 1) * fs]
        s = 0
        for a, b in zip(prev, cur):
            d = a - b
            s += d if d >= 0 else -d
        diffs.append(s / (fs * 255.0))
        prev = cur
    return diffs


def attach_climax(video, cands, log=None):
    """给候选帧追加音频 + 1 秒动作特征并计算高潮分（就地写入 15..23 字段）。"""
    out = _climax_pad(cands, CLIMAX_LEN)
    if not out:
        return out
    n = len(out)
    for x in out:
        while len(x) < CLIMAX_LEN:
            x.append(0.0)

    audio = _audio_envelope(video, log=log)
    motion = _motion_curve(video, log=log)

    rms_rows = [0.0] * n
    peak_rows = [0.0] * n
    pitch_rows = [0.0] * n
    pstd_rows = [0.0] * n
    jit_rows = [0.0] * n
    voiced_rows = [0.0] * n
    fm_rows = [0.0] * n
    fms_rows = [0.0] * n

    if audio:
        ar = audio["rms"]
        az = audio["zcr"]
        ap = audio["peak"]
        nf = len(ar)
        pitch_all = [z * 24000.0 for z in az]   # 48kHz 采样下 过零率*Fs/2 ≈ 主频
        for i, x in enumerate(out):
            t = float(x[0])
            i0 = max(0, int((t - 2.5) * 10))
            i1 = min(nf, i0 + 50)
            if i1 - i0 < 2:
                continue
            seg_r = ar[i0:i1]
            seg_p = pitch_all[i0:i1]
            k = len(seg_r)
            rm = sum(seg_r) / k
            pm = sum(seg_p) / k
            rms_rows[i] = rm
            pitch_rows[i] = pm
            peak_rows[i] = max(ap[i0:i1])
            pstd_rows[i] = (sum((v - pm) ** 2 for v in seg_p) / k) ** 0.5
            jit_rows[i] = sum(abs(seg_p[j + 1] - seg_p[j]) for j in range(k - 1)) / max(1, k - 1)
            voiced_rows[i] = sum(1 for r, p in zip(seg_r, seg_p)
                                 if r > -45.0 and 120.0 <= p <= 700.0) / k

    if motion:
        nl = len(motion)
        for i, x in enumerate(out):
            t = float(x[0])
            i0 = max(0, int(t) - 3)
            i1 = min(nl, int(t) + 3)
            seg = motion[i0:i1]
            if not seg:
                seg = [0.0]
            m = sum(seg) / len(seg)
            fm_rows[i] = m
            fms_rows[i] = (sum((v - m) ** 2 for v in seg) / len(seg)) ** 0.5
    else:
        fm_rows = [float(x[6]) for x in out]

    rq = _pct_ranks([float(x[2]) for x in out])
    rhl = _pct_ranks([float(x[1]) for x in out])
    rmot = _pct_ranks([float(x[6]) for x in out])
    rfm = _pct_ranks(fm_rows) if motion else rmot
    rfms = _pct_ranks(fms_rows) if motion else [0.0] * n

    if audio:
        rrms = _pct_ranks(rms_rows)
        rps = _pct_ranks(pstd_rows)
        rjit = _pct_ranks(jit_rows)
        rvo = _pct_ranks(voiced_rows)
        for i in range(n):
            s = (0.30 * rq[i] + 0.22 * rfm[i] + 0.12 * rfms[i] + 0.16 * rps[i]
                 + 0.10 * rjit[i] + 0.06 * rrms[i] + 0.04 * (1.0 - rvo[i]))
            if rms_rows[i] < -40.0:      # 静音/片尾淡出：声音证据不可信，重罚
                s *= 0.4
            out[i][CLIMAX_SCORE] = round(max(0.0, min(1.0, s)), 4)
    else:
        for i in range(n):
            s = 0.45 * rq[i] + 0.30 * rfm[i] + 0.15 * rfms[i] + 0.10 * rhl[i]
            out[i][CLIMAX_SCORE] = round(max(0.0, min(1.0, s)), 4)

    for i, x in enumerate(out):
        x[CLIMAX_RMS] = round(rms_rows[i], 2)
        x[CLIMAX_PITCH] = round(pitch_rows[i], 1)
        x[CLIMAX_PITCH_STD] = round(pstd_rows[i], 1)
        x[CLIMAX_PITCH_JIT] = round(jit_rows[i], 1)
        x[CLIMAX_VOICED] = round(voiced_rows[i], 3)
        x[CLIMAX_MOTION] = round(fm_rows[i], 5)
        x[CLIMAX_MOTION_STD] = round(fms_rows[i], 5)
        x[CLIMAX_HAS_AUDIO] = 1.0 if audio else 0.0

    if log:
        parts = []
        if audio:
            parts.append("音频 %d 帧(0.1s)" % len(audio["rms"]))
        if motion:
            parts.append("动作曲线 %d 秒" % len(motion))
        log("高潮片段分析: " + (" + ".join(parts) if parts else "无音频/动作数据，改用特写评分"))
        if audio:
            log("  音频特征: 响度 %.1f~%.1f dB，音高 %.0f~%.0f Hz（变化标准差 %.0f~%.0f Hz）" % (
                min(rms_rows), max(rms_rows), min(pitch_rows), max(pitch_rows),
                min(pstd_rows), max(pstd_rows)))
        top = sorted(range(n), key=lambda i: -out[i][CLIMAX_SCORE])[:6]
        top.sort(key=lambda i: out[i][0])
        log("  高潮候选热门: " + ", ".join("%s(%.2f)" % (_fmt(out[i][0]), out[i][CLIMAX_SCORE])
                                            for i in top))
    return out


def _local_motion(video, t, half=3.0, timeout=120):
    """取 t 前后 half 秒内每秒帧差（0~1），用于候选段局部动作强度。"""
    w, h = 32, 18
    ss = max(0.0, float(t) - half)
    cmd = [FFMPEG, "-v", "error", "-nostdin", "-ss", "%.3f" % ss, "-t", "%.3f" % (2 * half),
           "-i", video, "-an", "-sn", "-vf", "fps=1,scale=%d:%d,format=gray" % (w, h),
           "-f", "rawvideo", "-"]
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=timeout, creationflags=0x08000000)
    except Exception:
        return []
    buf = p.stdout or b""
    fs = w * h
    n = len(buf) // fs
    if n < 2:
        return []
    diffs = []
    prev = buf[:fs]
    for i in range(1, n):
        cur = buf[i * fs:(i + 1) * fs]
        s = 0
        for a, b in zip(prev, cur):
            d = a - b
            s += d if d >= 0 else -d
        diffs.append(s / (fs * 255.0))
        prev = cur
    return diffs


def _audio_window(rms, pitch_all, t, half=2.5):
    """取 0.1 秒粒度特征在 t±half 秒窗口内的统计（纯 Python）。"""
    nf = len(rms)
    i0 = max(0, int((float(t) - half) * 10))
    i1 = min(nf, i0 + int(half * 20))
    if i1 - i0 < 2:
        return None
    seg_r = rms[i0:i1]
    seg_p = pitch_all[i0:i1]
    k = len(seg_r)
    rm = sum(seg_r) / k
    pm = sum(seg_p) / k
    pstd = (sum((v - pm) ** 2 for v in seg_p) / k) ** 0.5
    jit = sum(abs(seg_p[j + 1] - seg_p[j]) for j in range(k - 1)) / max(1, k - 1)
    voiced = sum(1 for r, p in zip(seg_r, seg_p)
                 if r > -45.0 and 120.0 <= p <= 700.0) / k
    return rm, pm, pstd, jit, voiced


def screen_climax(video, log=None, max_candidates=30, sample_sec=5.0, work_dir=None):
    """快速粗筛高潮候选（v1.2）：

    1) 先用整条音轨的 0.1 秒 RMS/过零率在 1 秒网格上打分，只取前 max_candidates 个
       （间隔优先 ≥8 秒，不够再逐步放宽）；不再对全片每 5 秒逐帧算肤色和全片动作曲线。
    2) 只对这些候选并行抽 192 宽缩略图做肤色/特写分，并并行取每段 ±3 秒的局部动作曲线。
    3) 音频四项 + 画面特写 + 局部动作按百分位秩合成「高潮分」，候选格式与 attach_climax
       完全兼容（24 字段），可直接交给 pick_climax / 预览。
    """
    import concurrent.futures
    from PIL import Image

    dur = _duration(video)
    if dur <= 0:
        if log:
            log("高潮粗筛: 读不到视频时长")
        return []
    audio = _audio_envelope(video, log=log)
    candidates = []
    if audio:
        rms = audio["rms"]
        pitch_all = [z * 24000.0 for z in audio["zcr"]]
        grid = []
        t = 0.5
        while t < dur - 0.5:
            f = _audio_window(rms, pitch_all, t, 2.5)
            if f is not None:
                grid.append((t, f))
            t += 1.0
        if grid:
            rm_v = [g[1][0] for g in grid]
            ps_v = [g[1][2] for g in grid]
            jt_v = [g[1][3] for g in grid]
            vo_v = [g[1][4] for g in grid]
            r_rms = _pct_ranks(rm_v)
            r_ps = _pct_ranks(ps_v)
            r_jt = _pct_ranks(jt_v)
            r_vo = _pct_ranks(vo_v)
            sc = []
            for i in range(len(grid)):
                s = (0.16 * r_ps[i] + 0.10 * r_jt[i] + 0.06 * r_rms[i]
                     + 0.04 * (1.0 - r_vo[i]))
                if rm_v[i] < -40.0:
                    s *= 0.4
                sc.append(s)
            smax = max(sc) if sc else 0.0
            if smax > 0:
                sc = [v / smax for v in sc]
            order = sorted(range(len(grid)), key=lambda i: -sc[i])
            picked = []
            for gap in (8.0, 5.0, 3.0, 1.0, 0.0):
                got = []
                for i in order:
                    if len(got) >= max_candidates:
                        break
                    if all(abs(grid[i][0] - grid[j][0]) >= gap for j in got):
                        got.append(i)
                if len(got) > len(picked):
                    picked = got
                if len(picked) >= max_candidates:
                    break
            gathered = []
            for i in order:
                if i in picked:
                    tt = grid[i][0]
                    if all(abs(tt - g) > 0.01 for g in gathered):
                        gathered.append(tt)
            candidates = sorted(gathered)
            if log:
                log("高潮粗筛: 音频 %d 帧(0.1s)，1 秒网格打分后取 %d 个候选（1 秒精度，间隔≥8s）" % (
                    len(rms), len(candidates)))
    if not candidates:
        # 无音轨 / 音频读取失败：退回全片均匀候选（仍只算这些候选的画面分和局部动作）
        step = max(float(sample_sec), dur / max(1, max_candidates))
        t = step * 0.5
        while t < dur and len(candidates) < max_candidates:
            candidates.append(t)
            t += step
        if log:
            log("高潮粗筛: 无可用音轨，改用 %d 个均匀候选做画面+动作评分" % len(candidates))
    if not candidates:
        return []

    tmp = work_dir or tempfile.mkdtemp(prefix="ltxscreen_")
    os.makedirs(tmp, exist_ok=True)
    try:
        def _extract(item):
            i, tv = item
            fp = os.path.join(tmp, "cand_%03d.jpg" % i)
            try:
                subprocess.run(
                    [FFMPEG, "-y", "-v", "error", "-nostdin", "-ss", "%.3f" % float(tv), "-i", video,
                     "-frames:v", "1", "-vf", "scale=192:-2", "-q:v", "4", "-an", fp],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
                    creationflags=0x08000000)
            except Exception:
                pass
            return i, (fp if (os.path.isfile(fp) and os.path.getsize(fp) > 0) else None)

        frames = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(candidates))) as ex:
            for i, fp in ex.map(_extract, list(enumerate(candidates))):
                if fp:
                    frames[i] = fp
        if log:
            log("高潮粗筛: 候选抽帧 %d/%d 张，开始画面特写 + 局部动作打分…" % (
                len(frames), len(candidates)))

        motions = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(candidates))) as ex:
            fut = {ex.submit(_local_motion, video, t): i for i, t in enumerate(candidates)}
            for f in concurrent.futures.as_completed(fut):
                i = fut[f]
                try:
                    motions[i] = f.result()
                except Exception:
                    motions[i] = []

        rows = []
        for i, t in enumerate(candidates):
            q = skin = center = tex = 0.0
            fp = frames.get(i)
            if fp:
                try:
                    with Image.open(fp) as im:
                        im2 = im.convert("RGB")
                        q, skin, center, tex, _dark = _score(im2)
                except Exception:
                    pass
            md = motions.get(i) or []
            if md:
                fm = sum(md) / len(md)
                fms = (sum((v - fm) ** 2 for v in md) / len(md)) ** 0.5
            else:
                fm = fms = 0.0
            rows.append({"t": float(t), "q": q, "skin": skin, "center": center, "tex": tex,
                         "fm": fm, "fms": fms})

        n = len(rows)
        rq = _pct_ranks([r["q"] for r in rows])
        rfm = _pct_ranks([r["fm"] for r in rows])
        rfms = _pct_ranks([r["fms"] for r in rows])

        audio_ok = bool(audio)
        if audio:
            rms = audio["rms"]
            pitch_all = [z * 24000.0 for z in audio["zcr"]]
            feats = []
            for r in rows:
                feats.append(_audio_window(rms, pitch_all, r["t"], 2.5))
            rm_v = [f[0] if f else 0.0 for f in feats]
            pm_v = [f[1] if f else 0.0 for f in feats]
            ps_v = [f[2] if f else 0.0 for f in feats]
            jt_v = [f[3] if f else 0.0 for f in feats]
            vo_v = [f[4] if f else 0.0 for f in feats]
            rrms = _pct_ranks(rm_v)
            rps = _pct_ranks(ps_v)
            rjit = _pct_ranks(jt_v)
            rvo = _pct_ranks(vo_v)
        else:
            rm_v = pm_v = ps_v = jt_v = vo_v = [0.0] * n

        max_fm = max([r["fm"] for r in rows] or [0.0])
        out = []
        for i, r in enumerate(rows):
            if audio_ok:
                s = (0.30 * rq[i] + 0.22 * rfm[i] + 0.12 * rfms[i]
                     + 0.16 * rps[i] + 0.10 * rjit[i] + 0.06 * rrms[i] + 0.04 * (1.0 - rvo[i]))
                if rm_v[i] < -40.0:
                    s *= 0.4
            else:
                s = 0.45 * rq[i] + 0.30 * rfm[i] + 0.15 * rfms[i] + 0.10 * rq[i]
            s = round(max(0.0, min(1.0, s)), 4)
            mn = (min(1.0, r["fm"] / max_fm) if max_fm > 0 else 0.0)
            hl = r["q"] + MOTION_WEIGHT * mn
            out.append([r["t"], hl, r["q"], r["skin"], r["center"], r["tex"], mn,
                        0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
                        s, round(rm_v[i], 2), round(pm_v[i], 1), round(ps_v[i], 1),
                        round(jt_v[i], 1), round(vo_v[i], 3), round(r["fm"], 5),
                        round(r["fms"], 5), 1.0 if audio_ok else 0.0])
        out.sort(key=lambda c: c[0])
        if log:
            top = sorted(out, key=lambda c: -c[CLIMAX_SCORE])[:6]
            top.sort(key=lambda c: c[0])
            log("高潮片段分析(快速): 候选 %d 个；%s" % (
                len(out), ("音频 %d 帧 + 局部动作" % len(audio["rms"])) if audio_ok else "无音轨，画面+局部动作"))
            log("  高潮候选热门: " + ", ".join("%s(%.2f)" % (_fmt(c[0]), c[CLIMAX_SCORE]) for c in top))
        return out
    finally:
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


def pick_climax(cands, count, min_gap=15.0, use_closeup=False, log=None):
    """按高潮分挑 count 张（可选：NudeNet 私密部位命中 +0.25 分优先）。

    从 min_gap 开始贪心保证间隔，不够再把间隔逐级放宽；结果按时间升序。
    """
    if not cands or count <= 0:
        return []
    pool = [c for c in cands if len(c) > CLIMAX_SCORE]
    if not pool:
        return []

    def _vf(c):
        if len(c) > 10:
            return max(c[7] or 0.0, c[9] or 0.0)
        return 0.0

    ranks = []
    for c in pool:
        s = float(c[CLIMAX_SCORE] or 0.0)
        if use_closeup and _vf(c) >= NN_MIN_SCORE:
            s += 0.25
        ranks.append(s)
    order = sorted(range(len(pool)), key=lambda i: (-ranks[i], pool[i][0]))
    picked = []
    for gap in (min_gap, 10.0, 6.0, 3.0, 1.0, 0.0):
        got = []
        for i in order:
            if len(got) >= count:
                break
            if all(abs(pool[i][0] - pool[j][0]) >= gap for j in got):
                got.append(i)
        if len(got) > len(picked):
            picked = got
        if len(picked) >= count:
            break
    picked = picked[:count]
    res = [pool[i] for i in picked]
    res.sort(key=lambda c: c[0])
    if log:
        log("  高潮片段选中 %d 张（音频+动作+特写%s）" % (
            len(res), "，NudeNet 私密部位加分" if use_closeup else ""))
        for c in res:
            log("  高潮帧 %s 高潮分=%.2f 音频=%.0fHz/%.0fdB 动作=%.0f%% 私密=%.2f" % (
                _fmt(c[0]), float(c[CLIMAX_SCORE]), float(c[CLIMAX_PITCH]), float(c[CLIMAX_RMS]),
                float(c[CLIMAX_MOTION]) * 100.0, _vf(c)))
    return res


def preview_order(cands, mode="climax", limit=40):
    """候选预览排序：climax 按高潮分（含 NudeNet 加分），closeup 按私密部位/精彩分。"""
    if not cands:
        return []
    if mode == "climax":
        def _key(c):
            s = float(c[CLIMAX_SCORE]) if len(c) > CLIMAX_SCORE else 0.0
            vf = _vf_score(c)
            if vf >= NN_MIN_SCORE:
                s += 0.25
            return (-s, float(c[0]))
    else:
        def _key(c):
            f, fa = _gen_pair(c)
            m, _ma = _male_pair(c)
            fpri = f * (0.5 + min(1.0, fa * 10.0)) if f >= NN_MIN_SCORE else 0.0
            return (-fpri, -m, -float(c[1]))
    return sorted(cands, key=_key)[:limit]


def _gen_pair(c):
    if len(c) <= 10:
        return 0.0, 0.0
    fs, fa, a_s, a_a = c[7] or 0.0, c[8] or 0.0, c[9] or 0.0, c[10] or 0.0
    return (a_s, a_a) if a_s > fs else (fs, fa)


def _male_pair(c):
    if len(c) <= 12:
        return 0.0, 0.0
    return c[11] or 0.0, c[12] or 0.0


def _vf_score(c):
    return max(_gen_pair(c)[0], _male_pair(c)[0])
