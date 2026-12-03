"""Error-adjusted area estimator (src/atlas_area.py), checked against hand-worked numbers."""

import numpy as np

from src.atlas_area import error_adjusted


def test_perfect_map_keeps_its_areas():
    out = error_adjusted([70, 30], [0, 0, 0, 1, 1], [0, 0, 0, 1, 1], 2)
    assert np.allclose(out["area"], [70, 30]) and np.allclose(out["area_se"], 0)
    assert out["overall_accuracy"] == 1


def test_hand_worked_example():
    # Map: 80 units of class 0, 20 of class 1. Class-0 points: 3 right, 1 really class 1.
    # Class-1 points: both right. W = (0.8, 0.2); p = [[0.6, 0.2], [0, 0.2]].
    out = error_adjusted([80, 20], [0, 0, 0, 0, 1, 1], [0, 0, 0, 1, 1, 1], 2)
    assert np.allclose(out["area"], [60, 40])
    # SE of class-0 share: sqrt(0.8^2 * 0.75 * 0.25 / 3) = 0.2, times 100 units
    assert np.allclose(out["area_se"], [20, 20]) and np.allclose(out["area_ci95"], [39.2, 39.2])
    assert np.allclose(out["users_accuracy"], [0.75, 1])
    assert np.allclose(out["producers_accuracy"], [1, 0.5])
    assert np.isclose(out["overall_accuracy"], 0.8) and np.isclose(out["overall_accuracy_se"], 0.2)


def test_map_class_without_points_is_nan_not_hidden():
    out = error_adjusted([50, 50], [0, 0], [0, 0], 2)
    assert np.isnan(out["area"]).all()


def test_seed_summary_mean_std():
    from src.atlas_model_report import seed_summary
    runs = [{"classes": ["a"], "val_agreement": a, "val_macro_f1": f, "val_f1_per_class": {"a": f}}
            for a, f in [(0.9, 0.5), (0.8, 0.7)]]
    s = seed_summary(runs)
    assert s["val_agreement"] == {"mean": 0.85, "std": 0.05}
    assert s["val_f1_per_class"]["a"] == {"mean": 0.6, "std": 0.1}


def test_class_with_no_mapped_area_adds_nothing():
    # Class 2 is never mapped (0 km²) and has no points; class 0 points include one real class 2.
    out = error_adjusted([60, 40, 0], [0, 0, 0, 1, 1], [0, 0, 2, 1, 1], 3)
    assert np.allclose(out["area"], [40, 40, 20])
    assert not np.isnan(out["area_se"]).any() and np.isclose(out["overall_accuracy"], 0.8)
