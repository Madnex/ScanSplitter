"""Train a convolutional classifier over side offsets using only training albums."""

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from scansplitter.detector_v8.boundary import RADIUS


def model():
    layers = [nn.BatchNorm1d(12)]
    channels = 12
    for dilation in [1, 1, 2, 4, 1]:
        layers.extend(
            [
                nn.Conv1d(channels, 32, 5, padding=2 * dilation, dilation=dilation, bias=False),
                nn.BatchNorm1d(32),
                nn.SiLU(),
            ]
        )
        channels = 32
    return nn.Sequential(*layers, nn.Conv1d(32, 1, 1))


def train(data, device, seed=0, epochs=15):
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    net = model().to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=0.003)
    x = torch.from_numpy(data).to(device)
    offsets = torch.arange(-RADIUS, RADIUS + 1, device=device)
    for _ in range(epochs):
        order = rng.permutation(len(data))
        for start in range(0, len(order), 128):
            idx = torch.tensor(order[start : start + 128], device=device)
            batch = x.index_select(0, idx)
            shift = torch.randint(-40, 41, (len(idx), 1), device=device)
            positions = offsets + shift + 2 * RADIUS
            cropped = batch.gather(2, positions[:, None].expand(-1, batch.shape[1], -1))
            pred = net(cropped)[:, 0]
            target = F.softmax(-0.5 * ((offsets + shift) / 2.0) ** 2, dim=-1)
            loss = F.cross_entropy(pred, target)
            opt.zero_grad()
            loss.backward()
            opt.step()
    return net.eval().cpu()


def restore(path):
    net = model()
    net.load_state_dict(torch.load(path, weights_only=True, map_location="cpu"))
    return net.eval()


@torch.inference_mode()
def adjust(net, gray, boxes):
    from scansplitter.detector_v8.boundary import move, offsets, profiles

    if not boxes:
        return []
    x = np.concatenate([profiles(gray, box) for box in boxes])
    logits = net(torch.from_numpy(x))[:, 0].reshape(len(boxes), 4, -1).numpy()
    return [move(b, d) for b, d in zip(boxes, offsets(logits), strict=True)]
