"""Error-adjusted areas from a map and a sample of checked points (used in step 10.4).

The map's own pixel counts are biased: every map has mistakes. The fix (Olofsson et al. 2014,
"Good practices for estimating area and assessing accuracy of land change", stratified estimator
with the map classes as strata) uses the check points: for each map class, the share of its
points that really are each class. Areas come with a standard error and a 95% range (1.96 SE).

Our check points are a simple random sample, so the map classes are used as strata after the
fact (post-stratification); the same formulas apply.
"""

import numpy as np


def error_adjusted(map_area, map_class, ref_class, n_classes):
    """Areas and accuracies with standard errors.

    map_area: (n_classes,) mapped area per class (any unit; the answer uses the same unit).
    map_class, ref_class: per check point, the map's class and the checked class (int arrays).
    Returns a dict of numpy arrays. A map class needs >= 1 point for the areas and >= 2 for the
    standard errors; with fewer the answers are NaN (shown, never hidden).
    """
    map_area = np.asarray(map_area, dtype=float)
    total = map_area.sum()
    w = map_area / total                                          # W_i, map class share
    counts = np.zeros((n_classes, n_classes))                     # n_ij: map i, reference j
    np.add.at(counts, (np.asarray(map_class), np.asarray(ref_class)), 1)
    n_i = counts.sum(1)
    with np.errstate(invalid="ignore", divide="ignore"):
        share = counts / n_i[:, None]                             # n_ij / n_i
        # a map class with no mapped area adds nothing (and needs no points)
        p = np.where(w[:, None] == 0, 0, w[:, None] * share)     # p_ij, area proportions
        var_terms = np.where(w[:, None] == 0, 0,
                             w[:, None] ** 2 * share * (1 - share) / (n_i[:, None] - 1))
        area_share = p.sum(0)                                     # p_.j
        se_share = np.sqrt(var_terms.sum(0))
        users = np.diag(share)                                    # U_i = n_ii / n_i
        producers = np.diag(p) / area_share                       # P_j = p_jj / p_.j
        overall = np.diag(p).sum()
        se_overall = np.sqrt(np.sum(np.where(w == 0, 0, w ** 2 * users * (1 - users) / (n_i - 1))))
    return {"area": area_share * total, "area_se": se_share * total,
            "area_ci95": 1.96 * se_share * total, "users_accuracy": users,
            "producers_accuracy": producers, "overall_accuracy": overall,
            "overall_accuracy_se": se_overall, "points_per_map_class": n_i}
