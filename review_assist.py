"""仅用于人工点选的二次核对。模型不改动初筛标签、计时或复核状态。"""
import math
import threading
from pathlib import Path

from PIL import Image

_guard = threading.Lock()
_cache = None


def checked_region(values):
    if not isinstance(values, list) or len(values) != 4:
        raise ValueError("请在图片内框选一个区域")
    if any(type(n) not in (float, int) or not math.isfinite(n) or not 0 <= n <= 1 for n in values):
        raise ValueError("框选坐标超出图片")
    left, top, right, bottom = values
    if left >= right or top >= bottom:
        raise ValueError("请重新框选区域")
    return values


def compare(directory, event, payload, existing=None):
    import torch

    from clip_vision import encode

    global _cache
    index = payload.get("frame", 0)
    if type(index) is not int or not 0 <= index < max(1, len(event.get("frames") or [])):
        raise ValueError("图片序号无效")
    ref = event["frames"][index]["src"] if event.get("media_type") == "sequence" else event.get("scene")
    if not ref or not ref.startswith("/static/uploads/"):
        raise ValueError("找不到可核对的静态图片")
    image_path = (directory / Path(ref).name).resolve()
    if image_path.parent != directory.resolve() or not image_path.is_file():
        raise ValueError("证据图片不可用")
    region = checked_region(payload.get("region"))
    with Image.open(image_path) as im:
        x1, y1, x2, y2 = (a * b for a, b in zip(region, im.size * 2, strict=True))
        if min(x2-x1, y2-y1) < 4:
            raise ValueError("选区过小，请扩大范围")
        images = []
        for padding in (.03, .40):
            dx, dy = (x2-x1)*padding, (y2-y1)*padding
            rect = max(0, x1-dx), max(0, y1-dy), min(im.width, x2+dx), min(im.height, y2+dy)
            with im.crop(rect) as patch:
                images.append(patch.convert("RGB").resize((224, 224), Image.Resampling.BICUBIC))
    import numpy as np
    with _guard, torch.inference_mode():
        if _cache is None:
            folder = Path(__file__).parent / "models"
            device = torch.device("cuda:0" if torch.cuda.is_available() else "cpu")
            dtype = torch.float16 if device.type == 'cuda' else torch.float32
            if existing is None:
                blob = torch.load(folder / "review_visual.pt", weights_only=True, map_location="cpu")
                params = {k: v.to(device, dtype) for k, v in blob["visual"].items()}
            else:
                params, device, dtype = existing.params, existing.device, existing.dtype
            data = torch.load(folder / "review_prompts.pt", weights_only=True, map_location="cpu")
            _cache = params, data["embed"].to(device), data["labels"], device, dtype
        params, text, labels, device, dtype = _cache
        pixels = torch.from_numpy(np.stack([np.asarray(im) for im in images])).to(device) / 255.
        mean = pixels.new_tensor([.48145466, .4578275, .40821073])
        std = pixels.new_tensor([.26862954, .26130258, .27577711])
        pixels = (pixels - mean) / std
        features = encode(pixels.permute(0,3,1,2).contiguous().to(dtype), params)
        scores = (100 * features.float() @ text.T).cpu().tolist()
    winners, gaps = [], []
    for values in scores:
        groups = {}
        for label, value in zip(labels, values, strict=True):
            groups[label] = max(value, groups.get(label, -100))
        ranked = sorted(groups, key=groups.get, reverse=True)
        winners.append(ranked[0])
        gaps.append(groups[ranked[0]] - groups[ranked[1]])
    consistent = winners[0] == winners[1] and min(gaps) >= 1 and winners[0] != "其他场景"
    return dict(region=region, frame=index, local=winners[0], context=winners[1], consistent=consistent)

