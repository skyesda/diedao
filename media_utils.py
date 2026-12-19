"""图片 / 视频上传处理：格式校验、归一化、视频转码与抽帧。

- 图片统一经 Pillow 解码校验，按 EXIF 方向校正并转为浏览器可展示的标准格式；
- 视频统一经 ffmpeg 转码为 H.264 + AAC 的 MP4（faststart），并抽取封面与抽帧图片；
- 所有异常转为 MediaError，message 可直接展示给用户。
"""
from __future__ import annotations

import contextlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 120_000_000

# 部分 Windows 环境未注册 WebP 的 MIME 类型，显式补充以保证浏览器正确按图片加载
mimetypes.add_type("image/webp", ".webp")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".avi", ".mkv", ".webm", ".flv", ".wmv", ".mpg", ".mpeg", ".3gp", ".ts"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_VIDEO_BYTES = 180 * 1024 * 1024
MAX_IMAGE_SIDE = 4096
MAX_VIDEO_SAMPLES = 120


class MediaError(Exception):
    """上传媒体不可用，message 直接展示给用户。"""


def _find_tool(name: str):
    exe = name + (".exe" if os.name == "nt" else "")
    found = shutil.which(name) or shutil.which(exe)
    if found:
        return found
    candidates = []
    env_key = name.upper() + "_PATH"
    if os.environ.get(env_key):
        candidates.append(os.environ[env_key])
    for base in {sys.prefix, getattr(sys, "base_prefix", sys.prefix)}:
        root = Path(base).parent
        candidates += [root / "Scripts" / exe, root / "Library" / "bin" / exe, Path(base) / exe]
    candidates += [
        Path(r"C:\ffmpeg\bin") / exe,
        Path(r"C:\Program Files\ffmpeg\bin") / exe,
    ]
    for c in candidates:
        if c and Path(c).exists():
            return str(c)
    return None


FFMPEG = _find_tool("ffmpeg")
FFPROBE = _find_tool("ffprobe")


def media_capabilities() -> dict:
    return {
        "ffmpeg": bool(FFMPEG),
        "ffprobe": bool(FFPROBE),
        "image_exts": sorted(IMAGE_EXTS),
        "video_exts": sorted(VIDEO_EXTS),
    }


def _run(cmd, timeout=240):
    flags = 0
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        flags = subprocess.CREATE_NO_WINDOW
    return subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=flags)


def save_image(file_storage, upload_dir: Path):
    """校验并归一化上传图片，返回 (url, PIL.Image RGB, meta)。"""
    suffix = Path(file_storage.filename or "").suffix.lower()
    if suffix not in IMAGE_EXTS:
        raise MediaError("图片格式不支持，请上传 jpg / jpeg / png / bmp / webp / gif / tif 图片")
    upload_dir = Path(upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    raw = upload_dir / f"raw_{uuid.uuid4().hex[:10]}{suffix}"
    file_storage.save(raw)
    try:
        if raw.stat().st_size == 0:
            raise MediaError("图片文件为空，请重新选择")
        if raw.stat().st_size > MAX_IMAGE_BYTES:
            raise MediaError("图片文件超过 20MB 限制，请压缩后重试")
        try:
            with Image.open(raw) as im:
                if getattr(im, "n_frames", 1) != 1:
                    raise MediaError("仅支持单帧静态图片，请勿使用动图或多页文件")
                im.seek(0)
                im = ImageOps.exif_transpose(im)
                orig_w, orig_h = im.size
                if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                    rgba = im.convert("RGBA")
                    bg = Image.new("RGB", rgba.size, (255, 255, 255))
                    bg.paste(rgba, mask=rgba.split()[-1])
                    img = bg
                else:
                    img = im.convert("RGB")
        except MediaError:
            raise
        except Exception as exc:
            raise MediaError("图片无法解析，请确认文件未损坏且确为受支持的图片格式") from exc
        if max(img.size) > MAX_IMAGE_SIDE:
            img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.LANCZOS)
        out_ext = ".jpg" if suffix in (".jpg", ".jpeg") else (".webp" if suffix == ".webp" else ".png")
        name = f"img_{uuid.uuid4().hex[:12]}{out_ext}"
        out = upload_dir / name
        if out_ext == ".jpg":
            img.save(out, "JPEG", quality=90)
        elif out_ext == ".webp":
            img.save(out, "WEBP", quality=90)
        else:
            # 在前台上传路径上减轻无损压缩耗时，像素保持不变。
            img.save(out, "PNG", compress_level=1)
        meta = {
            "type": "image",
            "format": suffix.lstrip("."),
            "orig_width": orig_w,
            "orig_height": orig_h,
            "width": img.size[0],
            "height": img.size[1],
            "orig_bytes": raw.stat().st_size,
            "bytes": out.stat().st_size,
        }
        return f"/static/uploads/{name}", img, meta
    finally:
        with contextlib.suppress(OSError):
            raw.unlink()


def probe_video(path) -> dict | None:
    """读取视频元信息：宽高、时长、编码。失败返回 None。"""
    info = {}
    if FFPROBE:
        cmd = [
            FFPROBE, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name,width,height:format=duration,size",
            "-of", "json", str(path),
        ]
        try:
            proc = _run(cmd, timeout=30)
            if proc.returncode == 0:
                data = json.loads(proc.stdout.decode("utf-8", "ignore") or "{}")
                streams = data.get("streams") or []
                fmt = data.get("format") or {}
                if streams:
                    s = streams[0]
                    info["width"] = int(s.get("width") or 0)
                    info["height"] = int(s.get("height") or 0)
                    info["codec"] = s.get("codec_name") or ""
                try:
                    info["duration"] = float(fmt.get("duration") or 0)
                except (TypeError, ValueError):
                    info["duration"] = 0.0
        except Exception:
            info = {}
    if not info.get("width") or not info.get("height"):
        try:
            import cv2
            cap = cv2.VideoCapture(str(path))
            if cap.isOpened():
                info["width"] = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                info["height"] = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
                frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                info.setdefault("duration", round(frames / fps, 2) if fps > 0 and frames > 0 else 0.0)
                info.setdefault("codec", "")
            cap.release()
        except Exception:
            pass
    if not info.get("width") or not info.get("height"):
        return None
    return info


def _sample_video(src, upload_dir, uid, duration) -> list[dict]:
    """一次解码抽取带原始时间戳的画面，保持每个结果与帧文件一一对应。"""
    interval = max(0.5, duration / MAX_VIDEO_SAMPLES)
    pattern = upload_dir / f"vid_{uid}_f%03d.jpg"
    cmd = [
        FFMPEG, "-y", "-nostats", "-loglevel", "info", "-i", str(src),
        "-map", "0:v:0", "-an", "-vf",
        f"select=isnan(prev_selected_t)+gte(t-prev_selected_t\\,{interval - 0.001:.6f}),showinfo",
        "-fps_mode", "vfr", "-frames:v", str(MAX_VIDEO_SAMPLES), "-q:v", "2", str(pattern),
    ]
    try:
        proc = _run(cmd, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode:
        return []
    stamps = re.findall(r"\bpts_time:\s*(-?\d+(?:\.\d+)?(?:e[+-]?\d+)?)", proc.stderr.decode(errors="replace"))
    frames = []
    for index, stamp in enumerate(stamps[:MAX_VIDEO_SAMPLES], start=1):
        path = upload_dir / f"vid_{uid}_f{index:03d}.jpg"
        if path.is_file() and path.stat().st_size:
            frames.append({"t": float(stamp), "url": f"/static/uploads/{path.name}"})
    return frames


def save_video(file_storage, upload_dir: Path) -> dict:
    """校验并转码上传视频为 H.264 MP4，返回视频元信息（含封面与抽帧）。"""
    suffix = Path(file_storage.filename or "").suffix.lower()
    if suffix not in VIDEO_EXTS:
        raise MediaError("视频格式不支持，请上传 mp4 / mov / avi / mkv / webm / flv / wmv 等常见格式")
    if not FFMPEG:
        raise MediaError("服务器未检测到 ffmpeg，暂时无法处理视频，请联系管理员配置 ffmpeg")
    upload_dir = Path(upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    uid = uuid.uuid4().hex[:12]
    raw = upload_dir / f"raw_{uid}{suffix}"
    file_storage.save(raw)
    out = upload_dir / f"vid_{uid}.mp4"
    try:
        orig_bytes = raw.stat().st_size
        if orig_bytes == 0:
            raise MediaError("视频文件为空，请重新选择")
        if orig_bytes > MAX_VIDEO_BYTES:
            raise MediaError("视频文件超过 180MB 限制，请压缩或裁剪后重试")
        info = probe_video(raw)
        if not info:
            raise MediaError("视频无法解析，请确认文件未损坏且包含有效视频画面")
        w, h = int(info.get("width") or 0), int(info.get("height") or 0)
        target_w, target_h = w, h
        if w > 1280:
            target_w = 1280
            target_h = max(2, int(round(h * 1280.0 / w / 2.0)) * 2)
        elif w % 2 or h % 2:
            target_w, target_h = max(2, w - (w % 2)), max(2, h - (h % 2))
        base = [
            FFMPEG, "-y", "-loglevel", "error", "-i", str(raw),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        ]
        if (target_w, target_h) != (w, h):
            base += ["-s", f"{target_w}x{target_h}"]
        base += ["-movflags", "+faststart"]
        attempts = [base + ["-c:a", "aac", "-strict", "-2", "-b:a", "96k", str(out)], base + ["-an", str(out)]]
        ok = False
        kept_audio = False
        for attempt_idx, cmd in enumerate(attempts):
            try:
                proc = _run(cmd, timeout=240)
            except subprocess.TimeoutExpired as exc:
                raise MediaError("视频转码超时，请换用更短或更小的视频文件") from exc
            if proc.returncode == 0 and out.exists() and out.stat().st_size > 0:
                ok = True
                kept_audio = attempt_idx == 0
                break
            with contextlib.suppress(OSError):
                out.unlink()
        if not ok:
            raise MediaError("视频转码失败：文件可能损坏或采用了暂不支持的编码格式")
        new_info = probe_video(out) or {}
        if kept_audio and FFPROBE:
            try:
                ap = _run(
                    [
                        FFPROBE, "-v", "error", "-select_streams", "a:0",
                        "-show_entries", "stream=codec_name", "-of", "json", str(out),
                    ],
                    timeout=15,
                )
                if ap.returncode == 0:
                    kept_audio = bool((json.loads(ap.stdout.decode("utf-8", "ignore") or "{}").get("streams")) or [])
            except Exception:
                pass
        duration = float(new_info.get("duration") or info.get("duration") or 0.0)
        if duration <= 0:
            duration = 0.0
        frames = _sample_video(out, upload_dir, uid, duration)
        poster = frames[len(frames) // 2]["url"] if frames else None
        return {
            "type": "video",
            "url": f"/static/uploads/{out.name}",
            "poster": poster,
            "frames": frames,
            "duration": round(duration, 2),
            "width": int(new_info.get("width") or target_w),
            "height": int(new_info.get("height") or target_h),
            "codec": new_info.get("codec") or "h264",
            "audio_codec": "aac" if kept_audio else "",
            "src_format": suffix.lstrip("."),
            "src_codec": info.get("codec") or "",
            "src_width": w,
            "src_height": h,
            "orig_bytes": orig_bytes,
            "bytes": out.stat().st_size,
        }
    finally:
        with contextlib.suppress(OSError):
            raw.unlink()


def analyze_video(engine, upload_dir: Path, meta: dict) -> dict | None:
    """对视频抽帧画面调用 YOLO 引擎初筛。

    模型未加载或无抽帧时返回 None；否则返回：
    {"frames": [{"t","url","detections","elapsed_ms"}], "total": int, "elapsed_ms": int}
    """
    upload_dir = Path(upload_dir)
    frames = meta.get("frames") or []
    if not frames:
        return None
    analyzed = []
    started = time.perf_counter()
    for fr in frames:
        path = upload_dir / Path(fr["url"]).name
        if not path.exists():
            continue
        try:
            with Image.open(path) as im:
                result = engine.predict(im.convert("RGB"))
        except Exception:
            continue
        if not result or not result.get("available"):
            return None
        analyzed.append({
            "t": fr["t"],
            "url": fr["url"],
            "detections": result.get("detections") or [],
            "elapsed_ms": result.get("elapsed_ms") or 0,
            "scene_conf": result.get("scene_conf"),
        })
    if not analyzed:
        return None
    return {
        "frames": analyzed,
        "total": sum(len(f["detections"]) for f in analyzed),
        "elapsed_ms": round((time.perf_counter() - started) * 1000),
    }
