"""CLIP ViT-B/32 视觉特征提取。"""
import torch
from torch.nn import functional as F


def encode(x, params):
    def norm(z, prefix):
        return F.layer_norm(z, (768,), params[prefix + '.weight'], params[prefix + '.bias'])

    def linear(z, prefix):
        return F.linear(z, params[prefix + '.weight'], params[prefix + '.bias'])

    x = F.conv2d(x, params['conv1.weight'], stride=32).flatten(2).transpose(1, 2)
    token = params['class_embedding'].expand(len(x), 1, -1)
    x = norm(torch.cat((token, x), dim=1) + params['positional_embedding'], 'ln_pre')
    for i in range(12):
        key = f'transformer.resblocks.{i}.'
        qkv = F.linear(norm(x, key + 'ln_1'), params[key + 'attn.in_proj_weight'],
                       params[key + 'attn.in_proj_bias'])
        q, k, v = qkv.reshape(len(x), 50, 3, 12, 64).permute(2, 0, 3, 1, 4).unbind(0)
        values = F.scaled_dot_product_attention(q, k, v)
        x = x + linear(values.transpose(1, 2).reshape_as(x), key + 'attn.out_proj')
        h = linear(norm(x, key + 'ln_2'), key + 'mlp.c_fc')
        x = x + linear(h * torch.sigmoid(1.702 * h), key + 'mlp.c_proj')
    return F.normalize(norm(x[:, 0], 'ln_post') @ params['proj'], dim=1)


