"""Step 10.3: the atlas model's scores in one file, results/atlas_model.json.

    python -m src.atlas_model_report

Val scores are agreement with the tier-2 reference labels on the 60 val blocks (pixels where the
two public maps agree): they chose the settings and are never called accuracy. The chosen model
is reported as mean ± std over seeds 42, 43, 44; the plain-loss run (seed 42 only) is kept to
show the one choice made on val.
"""

import json
from pathlib import Path

import numpy as np

SEEDS = [42, 43, 44]
CHOSEN, PLAIN = "atlas_unet_weighted", "atlas_unet"


def load_metrics(run, seed):
    return json.loads(Path(f"models/{run}/seed{seed}/metrics.json").read_text(encoding="utf-8"))


def mean_std(values):
    return {"mean": round(float(np.mean(values)), 4), "std": round(float(np.std(values)), 4)}


def seed_summary(runs):
    """Mean ± std of agreement, macro F1 and per-class F1 over a list of metrics dicts."""
    classes = runs[0]["classes"]
    return {
        "val_agreement": mean_std([r["val_agreement"] for r in runs]),
        "val_macro_f1": mean_std([r["val_macro_f1"] for r in runs]),
        "val_f1_per_class": {c: mean_std([r["val_f1_per_class"][c] for r in runs])
                             for c in classes},
    }


def main():
    chosen = [load_metrics(CHOSEN, s) for s in SEEDS]
    plain = load_metrics(PLAIN, 42)
    out = {
        "made_by": "src/atlas_model_report.py",
        "what_val_means": "agreement with tier-2 reference labels (ESA WorldCover 2021 and Impact "
                          "Observatory 2021 where they agree) on 60 val blocks; not accuracy",
        "chosen_model": f"models/{CHOSEN}/seed<N> (U-Net, ResNet-34 ImageNet encoder, 6 bands, "
                        "class-weighted loss)",
        "seeds": SEEDS,
        "chosen": seed_summary(chosen),
        "choice_on_val_seed42": {
            "plain_loss": {k: plain[k] for k in ["val_agreement", "val_macro_f1",
                                                 "val_f1_per_class"]},
            "class_weighted": {k: chosen[0][k] for k in ["val_agreement", "val_macro_f1",
                                                         "val_f1_per_class"]},
            "picked": "class_weighted (higher val macro F1; the plain model never predicts "
                      "Mangroves)",
        },
        "map_model": f"models/{CHOSEN}/seed42 (one training run makes the maps)",
    }
    Path("results/atlas_model.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out["chosen"], indent=1))


if __name__ == "__main__":
    main()
