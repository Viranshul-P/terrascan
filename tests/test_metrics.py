"""Checks on macro-F1, using small examples worked out by hand."""

import pytest
import torch

from src.metrics import confusion_matrix, macro_f1, per_class_f1


def test_perfect_predictions_give_one():
    labels = torch.tensor([0, 1, 2, 2])
    assert macro_f1(labels, labels, num_classes=3) == pytest.approx(1.0)


def test_hand_worked_example():
    labels = torch.tensor([0, 0, 1, 1])
    preds = torch.tensor([0, 1, 1, 1])
    # class 0: TP 1, FP 0, FN 1 -> F1 = 2/(2+0+1) = 2/3
    # class 1: TP 2, FP 1, FN 0 -> F1 = 4/(4+1+0) = 4/5
    expected = (2 / 3 + 4 / 5) / 2
    assert macro_f1(preds, labels, num_classes=2) == pytest.approx(expected)


def test_every_class_counts_equally():
    # 9 images of class 0 all right, the 1 image of class 1 wrong:
    # accuracy is 0.9, but macro-F1 is pulled down by the missed small class.
    labels = torch.tensor([0] * 9 + [1])
    preds = torch.tensor([0] * 10)
    # class 0: TP 9, FP 1, FN 0 -> 18/19 ; class 1: TP 0 -> 0
    assert macro_f1(preds, labels, num_classes=2) == pytest.approx((18 / 19 + 0) / 2)


def test_per_class_f1_hand_worked():
    labels = torch.tensor([0, 0, 1, 1])
    preds = torch.tensor([0, 1, 1, 1])
    assert per_class_f1(preds, labels, num_classes=2) == pytest.approx([2 / 3, 4 / 5])


def test_confusion_matrix_rows_are_true_columns_are_predicted():
    labels = torch.tensor([0, 0, 1, 1, 2])
    preds = torch.tensor([0, 1, 1, 1, 0])
    expected = torch.tensor([[1, 1, 0], [0, 2, 0], [1, 0, 0]])
    matrix = confusion_matrix(preds, labels, num_classes=3)
    assert torch.equal(matrix, expected)
    assert matrix.sum() == len(labels)  # every image counted once


def test_absent_class_scores_zero_and_pulls_down_macro_f1():
    # class 2 never appears and is never predicted: no TP, FP or FN, so its F1 is 0.
    labels = torch.tensor([0, 1, 0, 1])
    preds = torch.tensor([0, 1, 0, 1])
    assert per_class_f1(preds, labels, num_classes=3) == pytest.approx([1.0, 1.0, 0.0])
    assert macro_f1(preds, labels, num_classes=3) == pytest.approx(2 / 3)


def test_confusion_matrix_diagonal_counts_correct_predictions():
    labels = torch.tensor([0, 1, 2, 2, 1, 0])
    preds = torch.tensor([0, 2, 2, 1, 1, 0])
    matrix = confusion_matrix(preds, labels, num_classes=3)
    assert matrix.diag().sum().item() == (preds == labels).sum().item()
