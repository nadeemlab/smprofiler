"""Check numerical stability of model fitting, and detection of a failed final fit."""
import numpy as np

from smprofiler.atlas.model_selection_fitting import ModelSelectionFitting


def test_fit_uses_double_precision():
    rng = np.random.default_rng(0)
    X = rng.gamma(2.0, 3.0, size=(2000, 4)).astype(np.float32)
    X = X / X.sum(axis=1)[:, np.newaxis]
    y = (X @ np.array([0.3, -0.1, 0.2, 0.4]) + 0.02 * rng.normal(size=len(X))).astype(np.float32)
    name, model, _, _ = ModelSelectionFitting.train_and_select_best(X, y, cv_folds=3)
    assert name == 'bayesian_ridge', name
    assert model.steps[-1][1].coef_.dtype == np.float64


def test_performance_collapse_detected():
    collapsed = ModelSelectionFitting.performance_collapsed
    assert collapsed(0.60, -183.0)
    assert collapsed(0.60, float('nan'))
    assert not collapsed(0.60, 0.59)
    assert not collapsed(0.03, 0.04)
    assert not collapsed(-0.0001, -0.0002)


def main():
    test_fit_uses_double_precision()
    test_performance_collapse_detected()
    print('atlas model fitting: OK')


if __name__ == '__main__':
    main()
