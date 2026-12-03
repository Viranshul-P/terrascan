"""Step 10.3: a U-Net that maps the 8 atlas classes from a 6-band 20 m composite.

    python -m src.atlas_train --config configs/atlas_unet.yaml --fast-dev-run   # 2 batches, 1 epoch
    python -m src.atlas_train --config configs/atlas_unet.yaml --seed 42

Inputs: the 2021 composites of the train / val blocks (data/splits/atlas_blocks.csv). Targets:
the tier-2 reference labels (two public maps that agree, src/atlas_labels.py); 255 = no label.
Val scores are AGREEMENT WITH THE REFERENCE MAPS, used only to choose settings, never called
accuracy. Saves models/<run_name>/seed<N>/: best.pt, config.yaml, metrics.json, history.csv.
"""

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
import segmentation_models_pytorch as smp
import torch
import torch.nn.functional as F

from src.atlas_composite import block_path
from src.atlas_grid import read_yaml
from src.atlas_labels import NO_LABEL, label_path
from src.india_ablation import dihedral
from src.train import save_run, seed_everything


def load_blocks(acfg, block_ids):
    """Bands (N, C, H, W) uint16 and labels (N, H, W) uint8 of the label-year composites.

    Pixels no clear scene saw (clear_count 0) get no label, so the model is not taught on them.
    """
    xs, ys = [], []
    n_bands = len(acfg["bands"])
    for block_id in block_ids:
        with rasterio.open(block_path(acfg, block_id, acfg["reference_year"])) as src:
            data = src.read()
        with rasterio.open(label_path(acfg, block_id)) as src:
            label = src.read(1)
        label[data[n_bands] == 0] = NO_LABEL
        xs.append(data[:n_bands])
        ys.append(label)
    return np.stack(xs), np.stack(ys)


def band_stats(x):
    """Mean and std per band of reflectance (value / 10000), over pixels that have data."""
    has = (x > 0).all(axis=1)  # (N, H, W)
    values = x.transpose(1, 0, 2, 3)[:, has] / 10000  # (C, pixels)
    return values.mean(axis=1).tolist(), values.std(axis=1).tolist()


def normalise(x, mean, std):
    """uint16 tensor (N, C, H, W) on any device -> standardised float32."""
    m = torch.tensor(mean, device=x.device).view(1, -1, 1, 1)
    s = torch.tensor(std, device=x.device).view(1, -1, 1, 1)
    return (x.float() / 10000 - m) / s


def random_crops(x, y, n, size, rng):
    """n random crops (uint16 (n, C, size, size), labels) and one random flip/turn per crop."""
    blocks = rng.integers(0, len(x), n)
    tops = rng.integers(0, x.shape[2] - size + 1, n)
    lefts = rng.integers(0, x.shape[3] - size + 1, n)
    xb = np.stack([x[b, :, t:t + size, s:s + size] for b, t, s in zip(blocks, tops, lefts)])
    yb = np.stack([y[b, t:t + size, s:s + size] for b, t, s in zip(blocks, tops, lefts)])
    xb, yb = torch.from_numpy(xb.astype(np.int32)), torch.from_numpy(yb.astype(np.int64))
    views = rng.integers(0, 8, n)
    xb = torch.stack([dihedral(xb[i:i + 1])[v][0] for i, v in enumerate(views)])
    yb = torch.stack([dihedral(yb[i:i + 1, None])[v][0, 0] for i, v in enumerate(views)])
    return xb, yb


def confusion(pred, target, n_classes):
    """(n, n) counts, row = reference class, column = predicted; unlabelled pixels skipped."""
    keep = target != NO_LABEL
    idx = target[keep].astype(np.int64) * n_classes + pred[keep]
    return np.bincount(idx, minlength=n_classes ** 2).reshape(n_classes, n_classes)


def scores(matrix, classes):
    """Overall agreement, F1 per class and macro F1 from a confusion matrix."""
    tp = np.diag(matrix).astype(float)
    denom = matrix.sum(0) + matrix.sum(1)  # 2TP + FP + FN
    f1 = np.where(denom > 0, 2 * tp / np.maximum(denom, 1), 0.0)
    return {"agreement": round(float(tp.sum() / matrix.sum()), 4),
            "macro_f1": round(float(f1.mean()), 4),
            "f1_per_class": dict(zip(classes, np.round(f1, 4).tolist()))}


def class_weights(y, n_classes, cap):
    """Loss weight per class: 1 / sqrt(share of labelled pixels), the commonest class = 1,
    capped so a class with almost no pixels (Wetland: ~1,000) cannot dominate the loss."""
    counts = np.bincount(y[y != NO_LABEL].ravel(), minlength=n_classes).astype(float)
    w = 1 / np.sqrt(np.maximum(counts, 1) / counts.sum())
    return np.minimum(w / w.min(), cap)


def pad_to(x, multiple=32):
    """Reflect-pad H and W up to a multiple (U-Net needs sizes divisible by 32)."""
    h, w = x.shape[-2:]
    return F.pad(x, (0, -w % multiple, 0, -h % multiple), mode="reflect")


@torch.no_grad()
def predict(model, x, mean, std, device, batch_size):
    """Class probabilities (N, classes, H, W) as float32 numpy, for uint16 blocks (N, C, H, W)."""
    model.eval()
    out = []
    for i in range(0, len(x), batch_size):
        xb = torch.from_numpy(x[i:i + batch_size].astype(np.int32)).to(device)
        h, w = xb.shape[-2:]
        with torch.autocast(device_type=device.type, dtype=torch.float16,
                            enabled=device.type == "cuda"):
            logits = model(pad_to(normalise(xb, mean, std)))[..., :h, :w]
        out.append(torch.softmax(logits.float(), 1).cpu().numpy())
    return np.concatenate(out)


def val_scores(model, x, y, mean, std, device, cfg, classes):
    """Val loss (cross-entropy on labelled pixels) and the confusion matrix."""
    probs = predict(model, x, mean, std, device, cfg["val_batch_size"])
    keep = y != NO_LABEL
    p_true = np.take_along_axis(probs, np.where(keep, y, 0)[:, None].astype(np.int64), 1)[:, 0]
    loss = float(-np.log(np.clip(p_true[keep], 1e-7, 1)).mean())
    return loss, confusion(probs.argmax(1), y, len(classes))


def build_model(cfg, n_bands, n_classes):
    return smp.Unet(cfg["encoder"], encoder_weights=cfg["encoder_weights"],
                    in_channels=n_bands, classes=n_classes)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/atlas_unet.yaml")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--fast-dev-run", action="store_true")
    args = parser.parse_args()
    cfg = read_yaml(args.config)
    acfg = read_yaml(cfg["atlas_config"])
    classes = acfg["classes"]
    seed_everything(args.seed)
    rng = np.random.default_rng(args.seed)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    split = pd.read_csv(acfg["split_csv"])
    train_ids = split[split.split == "train"].block_id.tolist()
    val_ids = split[split.split == "val"].block_id.tolist()
    max_batches, epochs, run_name = None, cfg["epochs"], cfg["run_name"]
    if args.fast_dev_run:
        train_ids, val_ids, max_batches, epochs = train_ids[:4], val_ids[:2], 2, 1
        run_name += "-fast-dev-run"
    x_train, y_train = load_blocks(acfg, train_ids)
    x_val, y_val = load_blocks(acfg, val_ids)
    mean, std = band_stats(x_train)
    print(f"train {len(train_ids)} blocks, val {len(val_ids)} blocks, device {device}", flush=True)

    model = build_model(cfg, len(acfg["bands"]), len(classes)).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=cfg["lr"],
                                  weight_decay=cfg["weight_decay"])
    steps = cfg["crops_per_epoch"] // cfg["batch_size"]
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, epochs * steps)
    scaler = torch.amp.GradScaler(enabled=device.type == "cuda")
    weights = None
    if cfg["class_weight_cap"]:
        weights = class_weights(y_train, len(classes), cfg["class_weight_cap"])
        print("class weights", dict(zip(classes, np.round(weights, 2).tolist())), flush=True)
        weights = torch.tensor(weights, dtype=torch.float32, device=device)
    loss_fn = torch.nn.CrossEntropyLoss(weight=weights, ignore_index=NO_LABEL)

    # Best epoch = highest val macro F1 (every class counts equally), not val loss: the weighted
    # variant optimises a weighted loss, so plain val loss would be unfair to it.
    best, best_state, history, waited, start = -1.0, None, [], 0, time.time()
    for epoch in range(1, epochs + 1):
        model.train()
        total = 0.0
        for step in range(steps if max_batches is None else max_batches):
            xb, yb = random_crops(x_train, y_train, cfg["batch_size"], cfg["crop_px"], rng)
            xb, yb = normalise(xb.to(device), mean, std), yb.to(device)
            optimizer.zero_grad()
            with torch.autocast(device_type=device.type, dtype=torch.float16,
                                enabled=device.type == "cuda"):
                loss = loss_fn(model(xb), yb)
            scaler.scale(loss).backward()
            scaler.step(optimizer)
            scaler.update()
            scheduler.step()
            total += loss.item()
        val_loss, matrix = val_scores(model, x_val, y_val, mean, std, device, cfg, classes)
        s = scores(matrix, classes)
        history.append({"epoch": epoch, "train_loss": total / (step + 1), "val_loss": val_loss,
                        "val_agreement": s["agreement"], "val_macro_f1": s["macro_f1"]})
        print(json.dumps(history[-1]), flush=True)
        if s["macro_f1"] > best:
            best, waited, best_matrix, best_epoch = s["macro_f1"], 0, matrix, epoch
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
        else:
            waited += 1
            if waited >= cfg["patience"]:
                break

    metrics = {"made_by": "src/atlas_train.py", "seed": args.seed,
               "note": "val = agreement with tier-2 reference labels (two public maps that agree), "
                       "not accuracy against truth",
               "best_epoch": best_epoch, **{f"val_{k}": v for k, v in
                                                    scores(best_matrix, classes).items()},
               "val_confusion": best_matrix.tolist(), "classes": classes,
               "norm_mean": mean, "norm_std": std, "epochs_run": epoch,
               "train_seconds": round(time.time() - start),
               "peak_gpu_mem_mb": round(torch.cuda.max_memory_allocated() / 1e6)
               if device.type == "cuda" else None}
    save_run(Path("models") / run_name / f"seed{args.seed}", best_state, cfg, metrics, history)
    print(json.dumps({k: v for k, v in metrics.items() if k != "val_confusion"}, indent=1))


if __name__ == "__main__":
    main()
