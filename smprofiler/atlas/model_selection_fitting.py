"""
Regression model candidates, cross-validated selection, and prediction with
per-sample standard deviation.

Only architectures whose predictive standard deviation depends on the input
``x`` **and** can be emitted as an ONNX output are candidates:

- ``bayesian_ridge``: Bayesian posterior predictive std.
- ``random_forest`` / ``extra_trees``: variance of the per-tree predictions, scaled
  by a calibration constant (see :func:`_tree_std_calibration`).

Gaussian process regression is excluded because its O(N^3) training cost cannot
use a meaningful fraction of the ~2M-cell atlas. Boosting and purely-mean
regressors are excluded because their standard deviation is either a single residual scale or
has no meaningful across-tree spread.

No ``StandardScaler`` is used: the z-score computed downstream is scale-free, and
the ONNX std subgraph for BayesianRidge folds the estimator's own centering in.
"""
import time

import numpy as np
from numpy.typing import NDArray
from sklearn.ensemble import ExtraTreesRegressor
from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import BayesianRidge
from sklearn.model_selection import cross_val_score
from sklearn.pipeline import Pipeline
from tqdm import tqdm

from smprofiler.standalone_utilities.log_formats import colorized_logger
from smprofiler.atlas.reporting import format_elapsed
from smprofiler.atlas.types import STD_METHODS

logger = colorized_logger(__name__)

TREE_METHODS = {'random_forest', 'extra_trees'}

# Bounded tree size keeps the exported TreeEnsembleRegressor at a few MB. Unbounded
# depth on the full atlas would produce graphs of tens to hundreds of MB.
#
# Trees are fitted in parallel on all cores. The fitted trees do not depend on `n_jobs`.
_TREE_PARAMETERS = dict(n_estimators=100, max_depth=8, min_samples_leaf=100, random_state=42, n_jobs=-1)

# Largest acceptable drop in R² from cross-validation to the held-out test set.
_MAX_R2_DROP = 0.1


class ModelSelectionFitting:
    @classmethod
    def train_and_select_best(
        cls,
        X_train: NDArray,
        y_train: NDArray,
        cv_folds: int = 5,
    ) -> tuple[str, Pipeline, float, float]:
        """
        Train all candidate models with k-fold cross-validation, select the one with highest R².

        Folds are evaluated one at a time, with the parallelism inside each fit. There are
        many more trees than folds, so this keeps all cores of a large machine busy, during
        the final refit as well, and avoids one copy of the training data per fold process.

        The data are converted to double precision for fitting. The sum-normalized features
        are exactly collinear (they add up to 1), and in single precision this can make
        BayesianRidge diverge when there are many cells.

        Returns:
            (best_model_name, fitted_best_model, cv_r2_mean, cv_r2_std)
        """
        X_train = X_train.astype(np.float64)
        y_train = y_train.astype(np.float64)
        candidates = cls.build_model_candidates()
        logger.info('  Training %d model candidates with %d-fold CV …', len(candidates), cv_folds)
        bar_format = '  {desc}: {n_fmt}/{total_fmt} [{bar}] {postfix}'
        performances: list[tuple[float, float]] = []
        for name, model_architecture in tqdm(candidates, desc='  CV candidates', leave=False, bar_format=bar_format):
            mean_r2, std_r2, elapsed = cls._score_architecture_on_data(model_architecture, X_train, y_train, cv_folds)
            logger.info('    %-28s R²=%+.4f ± %.4f  [%s]', name, mean_r2, std_r2, elapsed)
            performances.append((mean_r2, std_r2))

        def key(item: tuple[tuple[str, Pipeline], tuple[float, float]]):
            return item[1][0]

        (best_name, best_model), (best_r2, best_std) = sorted(list(zip(candidates, performances)), key=key, reverse=True)[0]
        logger.info('  → Refitting winner "%s" on full train set…', best_name)
        t0 = time.monotonic()
        best_model.fit(X_train, y_train)
        fitted_best_model = best_model
        elapsed = format_elapsed(time.monotonic() - t0)
        logger.info('  → Done in %s  (CV R²=%.4f ± %.4f)', elapsed, best_r2, best_std)
        return best_name, fitted_best_model, best_r2, best_std

    @classmethod
    def performance_collapsed(cls, cv_r2: float, test_r2: float) -> bool:
        """
        Whether the final refitted model is much worse on the test set than cross-validation
        indicated, i.e. whether something went wrong in the final fit.
        """
        return not test_r2 >= cv_r2 - _MAX_R2_DROP

    @classmethod
    def build_model_candidates(cls) -> list[tuple[str, Pipeline]]:
        """
        Return list of (name, pipeline) for all candidate models.

        The final step of each pipeline is named after the candidate, so
        :func:`predict_with_std` can dispatch on the name.
        """
        return [
            ('bayesian_ridge', Pipeline([('bayesian_ridge', BayesianRidge())])),
            ('random_forest', Pipeline([('random_forest', RandomForestRegressor(**_TREE_PARAMETERS))])),
            ('extra_trees', Pipeline([('extra_trees', ExtraTreesRegressor(**_TREE_PARAMETERS))])),
        ]

    @classmethod
    def _score_architecture_on_data(
        cls,
        architecture: Pipeline,
        X: NDArray,
        y: NDArray,
        cv_folds: int,
    ) -> tuple[float, float, str]:
        t0 = time.monotonic()
        scores = cross_val_score(architecture, X, y, cv=cv_folds, scoring='r2', n_jobs=1)
        mean_r2 = float(scores.mean())
        std_r2 = float(scores.std())
        elapsed = format_elapsed(time.monotonic() - t0)
        return mean_r2, std_r2, elapsed

    @classmethod
    def predict_with_std(
        cls,
        model: Pipeline,
        model_name: str,
        X_normalized: NDArray,
        calibration: float = 1.0,
    ) -> tuple[NDArray, NDArray]:
        """
        Return (mean, std) for a fitted candidate evaluated on sum-normalized inputs.

        The std is per-sample and depends on the input. For the tree ensembles it is
        `calibration` times the spread of the per-tree predictions (`calibration` is
        ignored by BayesianRidge, whose posterior std is already on the predictive
        scale). This is the Python reference that the exported ONNX graph is validated
        against.

        Raises:
            ValueError: for a model outside :data:`STD_METHODS`.
        """
        if model_name not in STD_METHODS:
            raise ValueError(
                f'Model "{model_name}" has no input-dependent predictive std; '
                f'only {sorted(STD_METHODS)} are supported.'
            )
        X_transformed = X_normalized
        for _, step in model.steps[:-1]:
            X_transformed = step.transform(X_transformed)
        estimator = model.steps[-1][1]
        if model_name in TREE_METHODS:
            per_tree = np.column_stack([tree.predict(X_transformed) for tree in estimator.estimators_])
            return per_tree.mean(axis=1), calibration * per_tree.std(axis=1)
        mean, std = estimator.predict(X_transformed, return_std=True)
        return mean, std

    @classmethod
    def tree_std_calibration(cls, residuals: NDArray, spread: NDArray) -> float:
        residuals = np.asarray(residuals, dtype=np.float64)
        spread = np.asarray(spread, dtype=np.float64)
        positive = spread > 0
        if not positive.any():
            return 1.0
        ratio = residuals[positive] / spread[positive]
        lo, hi = np.percentile(ratio, [1, 99])
        ratio = np.clip(ratio, lo, hi)
        return float(np.sqrt(np.mean(ratio ** 2)))

