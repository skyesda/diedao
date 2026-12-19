"""整图动作复查。用于初筛的视觉判别器，输出只表示是否有足够的反证。"""
import json
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from clip_vision import encode


class PostureVerifier:
    def __init__(self, directory, device):
        self.device = torch.device('cpu' if device == 'cpu' else 'cuda:0')
        self.dtype = torch.float16 if self.device.type == 'cuda' else torch.float32
        visual = torch.load(directory / "review_visual.pt", map_location="cpu", weights_only=True)
        self.params = {k: v.to(self.device, self.dtype) for k, v in visual["visual"].items()}
        prompts = torch.load(directory / "review_prompts.pt", map_location="cpu", weights_only=True)
        self.text = prompts["embed"].to(self.device)
        self.labels = prompts["labels"]
        coef = json.loads((directory / "posture_gate.json").read_text(encoding="utf-8"))
        self.weight = torch.tensor(coef["weight"], device=self.device, dtype=torch.float32)
        self.bias = float(coef["bias"])
        if self.weight.shape != (self.text.shape[1],) or "倒地姿态" not in self.labels:
            raise ValueError("动作判别器和视觉编码器不匹配")

    @torch.inference_mode()
    def check(self, image):
        if isinstance(image, (str, Path)):
            with Image.open(image) as im:
                return self.check(im.convert("RGB"))
        view = image.convert("RGB").resize((224, 224), Image.Resampling.BICUBIC)
        pixels = torch.from_numpy(np.array(view)).to(self.device) / 255.
        pixels = ((pixels - pixels.new_tensor([.48145466, .4578275, .40821073]))
                  / pixels.new_tensor([.26862954, .26130258, .27577711]))
        feature = encode(pixels.permute(2, 0, 1)[None].contiguous().to(self.dtype), self.params).float()
        score = float((feature @ self.weight).item() + self.bias)
        values = (100 * feature @ self.text.T).flatten().tolist()
        by_label = {}
        for label, value in zip(self.labels, values, strict=True):
            by_label[label] = max(value, by_label.get(label, -100))
        best = max(by_label, key=by_label.get)
        gap = by_label[best] - by_label['倒地姿态']
        return best, score, gap

    @staticmethod
    def contradicts(label, score, gap, box_conf):
        # 线性判别分数和文本相似度均非概率，不作为框的置信度显示。
        if box_conf >= .80 or label == "倒地姿态":
            return False
        if label in ("其他场景", "躺卧休息"):
            return score < -.80
        if label in ("系鞋带", "拍照下蹲") and gap >= 2 and score < -.10 and box_conf < .65:
            return True
        return score < -.50 or (score < -.40 and gap >= .50)
