"""Frozen DINOv2 features and album-held-out segmentation heads."""

import argparse
import hashlib
from pathlib import Path

import cv2
import numpy as np
import timm
import torch

from benchmarks.hillclimb import cache, manifest
from benchmarks.v8.archive_data import archive_cases
from benchmarks.v8.augment import alternate
from benchmarks.v8.geometry import target

DIGEST = "b938bf1bc15cd2ec0feacfe3a1bb553fe8ea9ca46a7e1d8d00217f29aef60cd9"
SIDE = 1120


def architecture():
    return timm.create_model(
        "vit_small_patch14_dinov2.lvd142m", pretrained=False, dynamic_img_size=True
    )


def backbone(path, device):
    if cache.sha256_file(path) != DIGEST:
        raise ValueError("Unexpected DINOv2 weights")
    net = architecture()
    state = torch.load(path, weights_only=True, map_location="cpu")
    state.pop("mask_token")
    net.load_state_dict(state)
    return net.requires_grad_(False).eval().to(device)


def extract(net, images):
    x = images.permute(0, 3, 1, 2).float() / 255
    x = (x - x.new_tensor([0.485, 0.456, 0.406])[None, :, None, None]) / x.new_tensor(
        [0.229, 0.224, 0.225]
    )[None, :, None, None]
    return torch.cat(net.get_intermediate_layers(x, n=[3, 7, 11], reshape=True, norm=True), dim=1)


def prepare(image):
    h, w = image.shape[:2]
    s = SIDE / max(w, h)
    canvas = np.full((SIDE, SIDE, 3), 128, np.uint8)
    small = cv2.resize(image, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
    canvas[: small.shape[0], : small.shape[1]] = small[:, :, ::-1]
    return canvas


def dev():
    return manifest.cases_for_tier(manifest.load(), "dev")


def feature_path(root, case):
    # Manifest IDs must not become arbitrary paths on the host.
    return root / (hashlib.sha256(case["id"].encode()).hexdigest() + ".npy")


def build(args):
    net = backbone(args.weights, args.device)
    cases = dev()
    if args.archive:
        cases.extend(archive_cases(args.archive))
    for i in range(0, len(cases), 2):
        chunk = cases[i : i + 2]
        batch = []
        for c in chunk:
            img = cv2.imread(c["image"], cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
            if img is None or tuple(c["image_size"]) != img.shape[1::-1]:
                raise ValueError(f"Missing scan or size mismatch for {c['id']}")
            if args.augment:
                canvas, boxes = alternate(img, c["rectangles"], c["id"], SIDE)
                batch.append(canvas[:, :, ::-1])
                np.save(
                    feature_path(args.root, c).with_suffix(".mask.npy"), target(boxes, (SIDE, SIDE))
                )
            else:
                batch.append(prepare(img))
        f = extract(net, torch.tensor(np.stack(batch), device=args.device)).half().cpu().numpy()
        for c, v in zip(chunk, f, strict=True):
            np.save(feature_path(args.root, c), v)
        if i % 20 == 0:
            print(i, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("weights", type=Path)
    p.add_argument("--device", default="cpu")
    p.add_argument("--augment", action="store_true")
    p.add_argument(
        "--archive", type=Path, help="Additional public page prelabels for archive_study"
    )
    args = p.parse_args()
    args.root.mkdir()
    cv2.setNumThreads(1)
    build(args)
