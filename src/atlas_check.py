"""Step 10.2b: picture sheets for labelling the random check points by eye (tier 1C).

    python -m src.atlas_check sheets      # imagery/atlas/check_sheets/sheet_NN.png, 10 points each

Each row is one point: 2018 and 2026 true colour (1.3 km around the point), 2026 false colour
(near infrared as red, so plants are bright red), and a 5 km true-colour view for context. The
point's 20 m pixel is outlined. The sheets show imagery only: no model output and no reference
map, so the labels made from them are blind (CLAUDE.md tier 1C).
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from rasterio.merge import merge

from src.atlas_composite import block_path, blocks_table
from src.atlas_grid import read_yaml

YEARS = ["2018", "2026"]
CHIP_PX, CONTEXT_PX, PER_SHEET = 64, 256, 10


def chip(cfg, blocks, year, x, y, size_px):
    """(size, size, bands) uint16 with the pixel whose top-left corner is (x, y) at [size // 2,
    size // 2]; mosaicked over the blocks, 0 = no data. Bounds fall on pixel edges (no resampling).
    """
    pixel = cfg["grid"]["pixel_m"]
    left, top = x - size_px // 2 * pixel, y + size_px // 2 * pixel
    right, bottom = left + size_px * pixel, top - size_px * pixel
    block_m = cfg["grid"]["block_px"] * cfg["grid"]["pixel_m"]
    near = blocks[(blocks.x_min < right) & (blocks.x_min + block_m > left)
                  & (blocks.y_max > bottom) & (blocks.y_max - block_m < top)]
    files = [p for p in (block_path(cfg, b, year) for b in near.block_id) if p.exists()]
    n_bands = len(cfg["bands"])
    if not files:
        return np.zeros((size_px, size_px, n_bands), dtype=np.uint16)
    data, _ = merge(files, bounds=(left, bottom, right, top), indexes=list(range(1, n_bands + 1)),
                    nodata=0)
    return data[:, :size_px, :size_px].transpose(1, 2, 0)


def true_colour(c):
    return np.clip(c[..., [2, 1, 0]] / 3000, 0, 1)  # B04, B03, B02


def false_colour(c):
    return np.clip(c[..., [3, 2, 1]] / [5000, 3000, 3000], 0, 1)  # B08, B04, B03


def pixel_corner(point, cfg):
    """The grid-CRS top-left corner of the 20 m pixel the point falls in."""
    pixel = cfg["grid"]["pixel_m"]
    return point.block_x_min + point.px_col * pixel, point.block_y_max - point.px_row * pixel


def sheets(cfg):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    blocks = blocks_table(cfg)
    points = pd.read_csv(cfg["check_points"]["csv"]).merge(
        blocks[["block_id", "x_min", "y_max"]].rename(
            columns={"x_min": "block_x_min", "y_max": "block_y_max"}), on="block_id")
    out = Path(cfg["check_points"]["sheet_dir"])
    out.mkdir(parents=True, exist_ok=True)
    for first in range(0, len(points), PER_SHEET):
        part = points.iloc[first:first + PER_SHEET]
        fig, axes = plt.subplots(len(part), 4, figsize=(8, 2.1 * len(part)), squeeze=False)
        for ax_row, point in zip(axes, part.itertuples()):
            x, y = pixel_corner(point, cfg)
            near = {yr: chip(cfg, blocks, yr, x, y, CHIP_PX) for yr in YEARS}
            wide = chip(cfg, blocks, "2026", x, y, CONTEXT_PX)
            panels = [(true_colour(near["2018"]), "2018"), (true_colour(near["2026"]), "2026"),
                      (false_colour(near["2026"]), "2026 NIR"), (true_colour(wide), "2026, 5 km")]
            for ax, (image, title) in zip(ax_row, panels):
                ax.imshow(image, interpolation="nearest")
                size = image.shape[0]
                ax.add_patch(Rectangle((size // 2 - 0.5, size // 2 - 0.5), 1, 1, fill=False,
                                       edgecolor="yellow" if size == CHIP_PX else "red", lw=1))
                ax.set_title(f"{point.point_id} {title}", fontsize=7)
                ax.set_axis_off()
            # the 1.3 km chip's outline inside the 5 km view
            off = CONTEXT_PX // 2 - CHIP_PX // 2 - 0.5
            ax_row[3].add_patch(Rectangle((off, off), CHIP_PX, CHIP_PX, fill=False,
                                          edgecolor="white", lw=0.6))
        fig.tight_layout()
        fig.savefig(out / f"sheet_{first // PER_SHEET:02d}.png", dpi=90)
        plt.close(fig)
        print(f"sheet {first // PER_SHEET:02d}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/atlas.yaml")
    parser.add_argument("cmd", choices=["sheets"])
    args = parser.parse_args()
    sheets(read_yaml(args.config))


if __name__ == "__main__":
    main()
