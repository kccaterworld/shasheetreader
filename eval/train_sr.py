"""Train the score-video enlarger on the pairs from make_sr_data.py, and export it for the app.

The network works at the size the video shows the page, then makes it five times larger with a
pixel shuffle, adding what it learned to a plain bilinear enlargement: it only has to learn
what blur and compression took away. It is small on purpose, so the app can run it on a CPU in
a few seconds a page.

Usage:
  uv run --group eval --group sr python eval/train_sr.py [--steps 30000] [--channels 32]
"""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image
from torch import nn

ROOT = Path(__file__).resolve().parent
PAIRS = ROOT / "corpus/sr-pairs"
OUT = ROOT.parent / "src/shasheetreader/video/enlarger.onnx"
CHECKPOINTS = ROOT / "runs/sr"
SCALE = 5


class Block(nn.Module):
    def __init__(self, channels: int) -> None:
        super().__init__()
        self.a = nn.Conv2d(channels, channels, 3, padding=1)
        self.b = nn.Conv2d(channels, channels, 3, padding=1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return x + self.b(F.relu(self.a(x)))


class Enlarger(nn.Module):
    """1 x H x W grey levels in [0, 1] -> 1 x 5H x 5W."""

    def __init__(self, channels: int = 32, blocks: int = 8) -> None:
        super().__init__()
        self.head = nn.Conv2d(1, channels, 3, padding=1)
        self.body = nn.Sequential(*[Block(channels) for _ in range(blocks)])
        self.join = nn.Conv2d(channels, channels, 3, padding=1)
        self.tail = nn.Conv2d(channels, SCALE * SCALE, 3, padding=1)
        self.shuffle = nn.PixelShuffle(SCALE)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        base = F.interpolate(x, scale_factor=SCALE, mode="bilinear", align_corners=False)
        features = self.head(x)
        features = features + self.join(self.body(features))
        return base + self.shuffle(self.tail(features))


class Patches(torch.utils.data.IterableDataset):
    """Random patch pairs with print in them, forever."""

    def __init__(self, names: list[str], patch: int, seed: int) -> None:
        self.names, self.patch, self.seed = names, patch, seed

    def __iter__(self):
        info = torch.utils.data.get_worker_info()
        rng = random.Random(self.seed + (info.id if info else 0))
        small = {n: np.asarray(Image.open(PAIRS / f"{n}.png")) for n in self.names}
        large = {n: np.load(PAIRS / f"{n}.npy", mmap_mode="r") for n in self.names}
        weights = [small[n].size for n in self.names]
        p = self.patch
        while True:
            name = rng.choices(self.names, weights)[0]
            lo = small[name]
            h, w = lo.shape
            if h <= p or w <= p:
                continue
            for _ in range(8):
                y, x = rng.randrange(h - p), rng.randrange(w - p)
                if lo[y : y + p, x : x + p].min() < 128:
                    break
            hi = large[name][SCALE * y : SCALE * (y + p), SCALE * x : SCALE * (x + p)]
            yield (
                torch.from_numpy(lo[y : y + p, x : x + p].astype(np.float32) / 255)[None],
                torch.from_numpy(np.asarray(hi, np.float32) / 255)[None],
            )


def export(model: Enlarger, out: Path) -> None:
    """The network as ONNX, for any page size, to run on a CPU without PyTorch."""
    model.cpu().eval()
    axes = {"page": {2: "h", 3: "w"}, "enlarged": {2: "H", 3: "W"}}
    torch.onnx.export(model, torch.zeros(1, 1, 64, 64), out, input_names=["page"],
                      output_names=["enlarged"], opset_version=17, dynamo=False,
                      dynamic_axes=axes)  # fmt: skip


def psnr(a: torch.Tensor, b: torch.Tensor) -> float:
    return float(-10 * torch.log10(F.mse_loss(a.clamp(0, 1), b) + 1e-10))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--steps", type=int, default=30000)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--patch", type=int, default=48)
    ap.add_argument("--channels", type=int, default=32)
    ap.add_argument("--blocks", type=int, default=8)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--export-only", action="store_true", help="export the saved checkpoint")
    args = ap.parse_args()
    CHECKPOINTS.mkdir(parents=True, exist_ok=True)
    checkpoint = CHECKPOINTS / f"enlarger-c{args.channels}b{args.blocks}.pt"
    if args.export_only:
        model = Enlarger(args.channels, args.blocks)
        model.load_state_dict(torch.load(checkpoint))
        export(model, args.out)
        print(f"{checkpoint} -> {args.out}")
        return

    names = sorted(p.stem for p in PAIRS.glob("*.png"))
    # Hold out whole pieces, not pages, so validation sees music the network has not.
    pieces = sorted({n.rsplit("-p", 1)[0] for n in names})
    random.Random(3).shuffle(pieces)
    held = set(pieces[: max(2, len(pieces) // 20)])
    train = [n for n in names if n.rsplit("-p", 1)[0] not in held]
    valid = [n for n in names if n.rsplit("-p", 1)[0] in held]
    print(f"{len(train)} training pages, {len(valid)} validation pages from {len(held)} pieces")

    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = Enlarger(args.channels, args.blocks).to(device)
    print(f"{sum(p.numel() for p in model.parameters())} weights on {device}")
    loader = torch.utils.data.DataLoader(Patches(train, args.patch, 1), batch_size=args.batch,
                                         num_workers=4, persistent_workers=True)  # fmt: skip
    check = torch.utils.data.DataLoader(Patches(valid, args.patch, 2), batch_size=64)
    fixed = [next(iter(check)) for _ in range(8)]
    baseline = np.mean([psnr(F.interpolate(lo, scale_factor=SCALE, mode="bilinear"), hi)
                        for lo, hi in fixed])  # fmt: skip
    print(f"validation PSNR of plain bilinear enlarging: {baseline:.2f} dB")

    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0)
    sched = torch.optim.lr_scheduler.LambdaLR(
        opt, lambda s: 0.5 * (1 + math.cos(math.pi * min(1.0, s / args.steps)))
    )
    best, start, running = -1.0, time.monotonic(), 0.0
    batches = iter(loader)
    for step in range(1, args.steps + 1):
        lo, hi = (t.to(device, non_blocking=True) for t in next(batches))
        with torch.autocast(device_type=device, dtype=torch.bfloat16, enabled=device == "cuda"):
            out = model(lo)
        loss = F.l1_loss(out.float(), hi)
        opt.zero_grad(set_to_none=True)
        loss.backward()
        opt.step()
        sched.step()
        running += loss.item()
        if step % 1000 == 0:
            model.eval()
            with torch.no_grad():
                score = np.mean([psnr(model(lo.to(device)), hi.to(device)) for lo, hi in fixed])
            model.train()
            print(f"step {step:6}  loss {running / 1000:.4f}  validation {score:.2f} dB  "
                  f"{time.monotonic() - start:.0f}s", flush=True)  # fmt: skip
            running = 0.0
            if score > best:
                best = score
                torch.save(model.state_dict(), checkpoint)

    model.load_state_dict(torch.load(checkpoint))
    export(model, args.out)
    args.out.with_suffix(".json").write_text(json.dumps({
        "scale": SCALE, "channels": args.channels, "blocks": args.blocks, "steps": args.steps,
        "validation_psnr": round(best, 2), "bilinear_psnr": round(float(baseline), 2),
        "training_pages": len(train),
    }, indent=1))  # fmt: skip
    print(f"best validation {best:.2f} dB (bilinear {baseline:.2f}) -> {args.out}")


if __name__ == "__main__":
    main()
