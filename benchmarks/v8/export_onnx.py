"""Export the frozen v8 networks for scansplitter.detector_v8 (needs torch, timm, onnx).

The DINOv2 encoder becomes one downloadable ONNX file. Its weights are already
float16-valued, so they are stored as float16 and cast back to float32 at load
time without changing a value. The trained heads go into the package itself.
"""

import argparse
from pathlib import Path

import numpy as np
import onnx
import torch
from onnx import TensorProto, helper, numpy_helper
from torch.nn import functional as F

from benchmarks.v8.inference import restore
from benchmarks.v8.train_boundary import restore as restore_boundary

LAYERS = (3, 7, 11)


def resample_matrix(source, side):
    """One axis of timm's antialiased bicubic position resampling."""
    if source == side:
        return torch.eye(source)
    eye = torch.eye(source)[None, :, :, None]
    return F.interpolate(
        eye, size=(side, 1), mode="bicubic", antialias=True, align_corners=False
    )[0, :, :, 0].T


class Encoder(torch.nn.Module):
    """Same output as transfer.extract, with position resampling as an input."""

    def __init__(self, net):
        super().__init__()
        self.net = net
        n = round((net.pos_embed.shape[1] - 1) ** 0.5)
        self.cls_pos = torch.nn.Parameter(net.pos_embed[:, :1].detach().clone())
        self.pos = torch.nn.Parameter(net.pos_embed[0, 1:].detach().reshape(n, n, -1).clone())
        self.register_buffer("mean", torch.tensor([0.485, 0.456, 0.406])[None, :, None, None])
        self.register_buffer("std", torch.tensor([0.229, 0.224, 0.225])[None, :, None, None])

    def attention(self, attn, x):
        # ONNX Runtime's own kernel works in blocks. A plain softmax over
        # 6,401 tokens would allocate about 1 GB per layer and is no faster.
        q, k, v = attn.qkv(x).chunk(3, dim=-1)
        out = torch.onnx.ops.symbolic(
            "com.microsoft::MultiHeadAttention",
            (q, k, v),
            attrs={"num_heads": attn.num_heads},
            dtype=q.dtype,
            shape=q.shape,
            version=1,
        )
        return attn.proj(out)

    def forward(self, images, resample):
        x = images.permute(0, 3, 1, 2).float() / 255
        x = self.net.patch_embed.proj((x - self.mean) / self.std)
        b, c, h, w = x.shape
        x = x.flatten(2).transpose(1, 2)
        pos = torch.matmul(resample, self.pos.permute(2, 0, 1))
        pos = torch.matmul(pos, resample.T).flatten(1).T[None]
        x = torch.cat([self.net.cls_token.expand(b, -1, -1) + self.cls_pos, x + pos], dim=1)
        outputs = []
        for i, block in enumerate(self.net.blocks):
            x = x + block.ls1(self.attention(block.attn, block.norm1(x)))
            x = x + block.ls2(block.mlp(block.norm2(x)))
            if i in LAYERS:
                y = self.net.norm(x)[:, 1:]
                outputs.append(y.transpose(1, 2).reshape(b, c, h, w))
        return torch.cat(outputs, dim=1)


class Boundary(torch.nn.Module):
    def __init__(self, edge, tilt):
        super().__init__()
        self.edge, self.tilt = edge, tilt

    def forward(self, profiles):
        return (self.edge(profiles) + self.tilt(profiles)) * 0.5


def store_half(model):
    """Store exactly representable float32 weights as float16."""
    saved = 0
    kept, casts = [], []
    for tensor in model.graph.initializer:
        if tensor.data_type == TensorProto.FLOAT:
            full = numpy_helper.to_array(tensor)
            half = full.astype(np.float16)
            if full.size > 64 and np.array_equal(half.astype(np.float32), full):
                name = tensor.name + "_half"
                kept.append(numpy_helper.from_array(half, name))
                casts.append(helper.make_node("Cast", [name], [tensor.name], to=TensorProto.FLOAT))
                saved += 1
                continue
        kept.append(tensor)
    del model.graph.initializer[:]
    model.graph.initializer.extend(kept)
    for i, node in enumerate(casts):
        model.graph.node.insert(i, node)
    return saved


def strip_metadata(message):
    """Remove exporter notes. They contain stack traces with local file paths."""
    for field, value in message.ListFields():
        if field.name in ("doc_string", "metadata_props"):
            message.ClearField(field.name)
        elif field.type == field.TYPE_MESSAGE:
            for item in value if field.is_repeated else [value]:
                strip_metadata(item)


def export(module, args, path, inputs, outputs, dynamic, half=False):
    program = torch.onnx.export(
        module.eval(),
        args,
        input_names=inputs,
        output_names=outputs,
        dynamic_shapes=dynamic,
        dynamo=True,
        opset_version=20,
    )
    model = program.model_proto
    if half:
        print("half-stored tensors:", store_half(model))
    strip_metadata(model)
    onnx.save(model, path)
    print(path.name, path.stat().st_size)


def main(root, encoder, package):
    net, head = restore(root / "v8-dino-01/encoder.pt", root / "v8-dino-01/full.pt")
    edge = restore_boundary(root / "v8-boundary-01/edge5.pt")
    tilt = restore_boundary(root / "v8-precision-01/a5.pt")
    dim = torch.export.Dim
    module = Encoder(net)
    grid = module.pos.shape[0]
    cells = dim("cells", min=2, max=128)
    with torch.inference_mode(False), torch.no_grad():
        export(
            module,
            (torch.zeros(2, 140, 140, 3, dtype=torch.uint8), resample_matrix(grid, 10)),
            encoder,
            ["images", "resample"],
            ["features"],
            ({0: dim("batch", min=1, max=64), 1: 14 * cells, 2: 14 * cells}, {0: cells}),
            half=True,
        )
        export(
            head,
            (torch.zeros(1, 1152, 80, 80),),
            package / "photo_mask.onnx",
            ["features"],
            ["logits"],
            None,
        )
        n = dim("sides", min=1, max=4096)
        length = dim("length", min=32, max=1024)
        export(
            Boundary(edge, tilt),
            (torch.zeros(8, 12, 441),),
            package / "boundary.onnx",
            ["profiles"],
            ["logits"],
            ({0: n, 2: length},),
        )
    np.savez(
        package / "weights.npz",
        page=np.load(root / "v8-verifier-01/full.npy"),
        crop=np.load(root / "v8-portrait-01/crop5.npy"),
        resample_page=resample_matrix(grid, 80).numpy(),
        resample_crop=resample_matrix(grid, 10).numpy(),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path, help="hillclimb directory with the v8 runs")
    p.add_argument("encoder", type=Path, help="output path of the encoder ONNX file")
    p.add_argument("package", type=Path, help="output directory of the packaged heads")
    main(**vars(p.parse_args()))
