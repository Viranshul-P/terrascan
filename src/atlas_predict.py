"""Step 10.4a: the 8-class map of every block of one year, from a trained atlas U-Net.

    python -m src.atlas_predict --year 2026 --model models/atlas_unet/seed42

Each block is read with a margin from its neighbours (500 + 2 x 38 = 576 px, a multiple of 32),
so the U-Net sees what is around the block edge; only the middle 500 px are kept. Writes one
uint8 GeoTIFF per block: band 1 class index (255 = no data), band 2 confidence (top class
probability x 100). Resumable: blocks already on disk are skipped.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import rasterio
import torch

from src.atlas_composite import block_grid, blocks_table, read_window
from src.atlas_grid import read_yaml
from src.atlas_labels import NO_LABEL
from src.atlas_train import build_model, predict

MARGIN = 38


def load_model(run_dir, device):
    """The trained U-Net and its normalisation stats from models/<run>/seed<N>/."""
    run_dir = Path(run_dir)
    cfg = read_yaml(run_dir / "config.yaml")
    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    model = build_model({**cfg, "encoder_weights": None}, len(metrics["norm_mean"]),
                        len(metrics["classes"]))
    model.load_state_dict(torch.load(run_dir / "best.pt", map_location=device))
    return model.to(device).eval(), metrics["norm_mean"], metrics["norm_std"]


def predict_block(model, block, acfg, blocks, year, mean, std, device):
    """(class, confidence) uint8 arrays (block_px, block_px) for one block."""
    size, pixel, n = acfg["grid"]["block_px"], acfg["grid"]["pixel_m"], len(acfg["bands"])
    win = read_window(acfg, blocks, year, block["x_min"] - MARGIN * pixel,
                      block["y_max"] + MARGIN * pixel, size + 2 * MARGIN, n + 1)
    probs = predict(model, win[..., :n].transpose(2, 0, 1)[None], mean, std, device, 1)[0]
    core = probs[:, MARGIN:MARGIN + size, MARGIN:MARGIN + size]
    no_data = win[MARGIN:MARGIN + size, MARGIN:MARGIN + size, n] == 0  # never a clear scene
    classes = core.argmax(0).astype(np.uint8)
    confidence = np.rint(core.max(0) * 100).astype(np.uint8)
    classes[no_data], confidence[no_data] = NO_LABEL, 0
    return classes, confidence


def map_path(acfg, year, block_id):
    return Path(acfg["map_dir"]) / year / f"{block_id}.tif"


def save_map(path, classes, confidence, grid):
    crs, transform, size = grid
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with rasterio.open(tmp, "w", driver="GTiff", width=size, height=size, count=2, dtype="uint8",
                       crs=crs, transform=transform, compress="deflate", tiled=True,
                       blockxsize=256, blockysize=256) as dst:
        dst.write(np.stack([classes, confidence]))
        dst.set_band_description(1, "class")
        dst.set_band_description(2, "confidence")
    tmp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/atlas.yaml")
    parser.add_argument("--year", required=True)
    parser.add_argument("--model", required=True, help="models/<run>/seed<N>")
    args = parser.parse_args()
    acfg = read_yaml(args.config)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model, mean, std = load_model(args.model, device)
    blocks = blocks_table(acfg)
    built = [b for _, b in blocks.iterrows()
             if (Path(acfg["composite_dir"]) / args.year / f"{b['block_id']}.tif").exists()]
    todo = [b for b in built if not map_path(acfg, args.year, b["block_id"]).exists()]
    print(f"{args.year}: {len(built)} blocks have a composite, {len(todo)} to map", flush=True)
    for n, block in enumerate(todo, start=1):
        classes, confidence = predict_block(model, block, acfg, blocks, args.year, mean, std,
                                            device)
        save_map(map_path(acfg, args.year, block["block_id"]), classes, confidence,
                 block_grid(block, acfg))
        if n % 50 == 0:
            print(f"{n}/{len(todo)}", flush=True)


if __name__ == "__main__":
    main()
