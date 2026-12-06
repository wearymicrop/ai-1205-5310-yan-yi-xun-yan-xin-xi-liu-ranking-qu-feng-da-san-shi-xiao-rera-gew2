"""Temperature-scaled logistic CVR calibration, OOD rejection, and guarded ECE/PR-AUC metrics."""

from __future__ import annotations

import math
from typing import Sequence

from .contracts import CalibrationEvalResult


def stable_sigmoid(logit: float) -> float:
    """Numerically stable sigmoid preventing overflow on extreme +/-500 logits."""
    x = float(logit)
    if not math.isfinite(x):
        return 0.0
    if x >= 0.0:
        z = math.exp(-min(700.0, x))
        return 1.0 / (1.0 + z)
    z = math.exp(max(-700.0, x))
    return z / (1.0 + z)


def euclidean_ood_distance(
    features: Sequence[float],
    centroid: Sequence[float],
) -> float:
    """Compute Euclidean distance from the in-distribution feature centroid for OOD detection."""
    if len(features) != len(centroid) or not features:
        return float("inf")
    sq_sum = 0.0
    for f, c in zip(features, centroid):
        if not math.isfinite(f) or not math.isfinite(c):
            return float("inf")
        diff = float(f) - float(c)
        sq_sum += diff * diff
    return math.sqrt(sq_sum)


def evaluate_calibration_and_pr_auc(
    logits: Sequence[float],
    labels: Sequence[int],
    temperature: float = 1.0,
    num_bins: int = 10,
) -> CalibrationEvalResult:
    """Evaluate ECE, LogLoss, and PR-AUC with empty-positive / all-negative guards."""
    n = min(len(logits), len(labels))
    if n == 0:
        return CalibrationEvalResult(
            ece=0.0,
            log_loss=0.0,
            pr_auc=0.0,
            sample_count=0,
            positive_count=0,
            status="EMPTY_EVAL_SET",
        )

    temp = max(1e-4, float(temperature))
    probs = [stable_sigmoid(float(logits[i]) / temp) for i in range(n)]
    ys = [1 if int(labels[i]) > 0 else 0 for i in range(n)]
    pos_count = sum(ys)

    eps = 1e-12
    loss_acc = 0.0
    for p, y in zip(probs, ys):
        pc = min(1.0 - eps, max(eps, p))
        loss_acc += -(y * math.log(pc) + (1 - y) * math.log(1.0 - pc))
    log_loss = loss_acc / n

    # Equal-width ECE bins on [0, 1]
    bins: list[list[tuple[float, int]]] = [[] for _ in range(max(1, num_bins))]
    for p, y in zip(probs, ys):
        idx = min(len(bins) - 1, max(0, int(p * len(bins))))
        bins[idx].append((p, y))
    ece = 0.0
    for bucket in bins:
        if not bucket:
            continue
        avg_conf = sum(p for p, _ in bucket) / len(bucket)
        avg_acc = sum(y for _, y in bucket) / len(bucket)
        ece += (len(bucket) / n) * abs(avg_conf - avg_acc)

    if pos_count == 0:
        return CalibrationEvalResult(
            ece=round(ece, 8),
            log_loss=round(log_loss, 8),
            pr_auc=0.0,
            sample_count=n,
            positive_count=0,
            status="EMPTY_POSITIVE_CLASS",
        )

    # Stepwise precision-recall AUC
    paired = sorted(zip(probs, ys), key=lambda item: -item[0])
    tp = 0
    fp = 0
    prev_recall = 0.0
    pr_auc = 0.0
    for _, y in paired:
        if y == 1:
            tp += 1
        else:
            fp += 1
        recall = tp / pos_count
        precision = tp / (tp + fp)
        pr_auc += precision * (recall - prev_recall)
        prev_recall = recall

    return CalibrationEvalResult(
        ece=round(ece, 8),
        log_loss=round(log_loss, 8),
        pr_auc=round(pr_auc, 8),
        sample_count=n,
        positive_count=pos_count,
        status="OK",
    )
