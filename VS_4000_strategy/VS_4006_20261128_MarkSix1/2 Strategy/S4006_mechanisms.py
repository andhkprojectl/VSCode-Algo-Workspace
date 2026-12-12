import copy
import math
import re
import warnings

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.exceptions import ConvergenceWarning
from sklearn.feature_selection import mutual_info_classif
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler


def expit(values):
    return 1.0 / (1.0 + np.exp(-np.clip(values, -500, 500)))


def logit(values):
    clipped = np.clip(values, 1e-12, 1 - 1e-12)
    return np.log(clipped / (1 - clipped))


def normalizeProbabilities(values, poolSize):
    probabilities = np.asarray(values, dtype=float).reshape(-1)
    if probabilities.size != poolSize or not np.isfinite(probabilities).all():
        raise ValueError(f"Expected {poolSize} finite ball scores")
    probabilities = np.clip(probabilities, 1e-9, 1 - 1e-9)
    target_sum = min(6.0, float(poolSize))
    scaled = probabilities * (target_sum / probabilities.sum())
    low, high = -1.0, 1.0
    for _ in range(60):
        midpoint = (low + high) / 2
        total = np.clip(scaled + midpoint, 1e-9, 1 - 1e-9).sum()
        if total < target_sum:
            low = midpoint
        else:
            high = midpoint
    return np.clip(scaled + (low + high) / 2, 1e-9, 1 - 1e-9)


def multiLabelLogLoss(yTrue, probabilities):
    losses = []
    for ball in range(yTrue.shape[1]):
        losses.append(log_loss(yTrue[:, ball], probabilities[:, ball], labels=[0, 1]))
    return float(np.mean(losses))


def _projectSimplex(values):
    ordered = np.sort(values)[::-1]
    cumulative = np.cumsum(ordered) - 1
    indices = np.arange(1, len(values) + 1)
    valid = ordered - cumulative / indices > 0
    rho = np.flatnonzero(valid)[-1]
    threshold = cumulative[rho] / (rho + 1)
    return np.maximum(values - threshold, 0.0)


def optimizeEnsembleWeights(predictions, yTrue, metric="log_loss"):
    count = len(predictions)
    if count == 0:
        raise ValueError("At least one mechanism is required")
    weights = np.full(count, 1.0 / count)
    stacked = np.stack(predictions)
    scale = yTrue.shape[0] * yTrue.shape[1]

    def objective(values):
        combined = np.clip(np.tensordot(values, stacked, axes=1), 1e-12, 1 - 1e-12)
        if metric == "brier":
            return float(np.mean((combined - yTrue) ** 2))
        return multiLabelLogLoss(yTrue, combined)

    for _ in range(500):
        combined = np.clip(np.tensordot(weights, stacked, axes=1), 1e-12, 1 - 1e-12)
        if metric == "brier":
            residual = 2 * (combined - yTrue) / scale
        else:
            residual = (combined - yTrue) / (combined * (1 - combined) * scale)
        gradient = np.stack([
            np.sum(residual * stacked[index]) for index in range(count)
        ])
        current_objective = objective(weights)
        step = 1.0
        while step >= 1e-10:
            candidate = _projectSimplex(weights - step * gradient)
            difference = candidate - weights
            sufficient_decrease = (
                current_objective + np.dot(gradient, difference)
                + np.dot(difference, difference) / (2 * step)
            )
            if objective(candidate) <= sufficient_decrease + 1e-12:
                break
            step *= 0.5
        if np.linalg.norm(candidate - weights) < 1e-9:
            weights = candidate
            break
        weights = candidate
    if not np.isfinite(weights).all() or weights.sum() <= 0:
        raise RuntimeError("Unable to optimize ensemble weights")
    return weights / weights.sum()


def _constantProbability(y):
    return float(np.clip(np.mean(y), 1e-6, 1 - 1e-6))


def _ballFeatureColumns(frame, ball):
    specific = {
        f"prev_main_{ball}",
        f"prev_extra_{ball}",
        f"ball_{ball}_gap",
    }
    specific.update(column for column in frame.columns if column.startswith(f"ball_{ball}_rate_"))
    generic = [
        column for column in frame.columns
        if not re.match(r"^(ball_\d+_|prev_main_\d+$|prev_extra_\d+$)", column)
    ]
    return generic + sorted(specific.intersection(frame.columns))


class BaseMechanism:
    name = ""
    version = "1"

    def __init__(self, config):
        self.config = config
        self.poolSize = int(config["poolSize"])
        self.randomSeed = int(config["randomSeed"])

    def fit(self, X, y, sequences=None):
        raise NotImplementedError

    def predictProba(self, X, sequence=None):
        raise NotImplementedError


class DirichletFrequencyMechanism(BaseMechanism):
    name = "M1"

    def fit(self, X, y, sequences=None):
        self.baseProbability_ = 6.0 / self.poolSize
        prior = float(self.config["frequencyPriorStrength"])
        counts = np.asarray(y, dtype=float).sum(axis=0)
        self.probabilities_ = (counts + prior * self.baseProbability_) / (len(y) + prior)
        return self

    def predictProba(self, X, sequence=None):
        return self.probabilities_.copy()


class RenewalHazardMechanism(BaseMechanism):
    name = "M2"

    def fit(self, X, y, sequences=None):
        outcomes = np.asarray(y, dtype=int)
        base = 6.0 / self.poolSize
        prior = float(self.config["hazardPriorStrength"])
        max_gap = max(20, len(outcomes))
        successes = np.zeros((self.poolSize, max_gap + 1))
        trials = np.zeros((self.poolSize, max_gap + 1))
        last_seen = np.full(self.poolSize, -1, dtype=int)
        for row in outcomes:
            gaps = np.where(last_seen >= 0, self._currentRow - last_seen, self._currentRow + 1)
            gaps = np.clip(gaps, 0, max_gap)
            for ball in range(self.poolSize):
                gap = gaps[ball]
                trials[ball, gap] += 1
                successes[ball, gap] += row[ball]
            last_seen[row.astype(bool)] = self._currentRow
            self._currentRow += 1
        self.currentGaps_ = np.clip(
            np.where(last_seen >= 0, len(outcomes) - last_seen, len(outcomes) + 1),
            0,
            max_gap,
        )
        self.hazards_ = (successes + prior * base) / (trials + prior)
        return self

    @property
    def _currentRow(self):
        return getattr(self, "currentRow_", 0)

    @_currentRow.setter
    def _currentRow(self, value):
        self.currentRow_ = value

    def predictProba(self, X, sequence=None):
        return self.hazards_[np.arange(self.poolSize), self.currentGaps_]


class PairCooccurrenceMechanism(BaseMechanism):
    name = "M3"

    def fit(self, X, y, sequences=None):
        outcomes = np.asarray(y, dtype=float)
        count = len(outcomes)
        prior = float(self.config["frequencyPriorStrength"])
        base = 6.0 / self.poolSize
        marginals = (outcomes.sum(axis=0) + prior * base) / (count + prior)
        pair_counts = outcomes.T @ outcomes
        expected = np.outer(marginals, marginals)
        observed = (pair_counts + prior * base * base) / (count + prior)
        self.pairScores_ = np.log(np.clip(observed, 1e-9, None) / np.clip(expected, 1e-9, None))
        np.fill_diagonal(self.pairScores_, 0.0)
        self.marginals_ = marginals
        return self

    def predictProba(self, X, sequence=None):
        top = np.argsort(-self.marginals_, kind="stable")[:6]
        compatibility = self.pairScores_[:, top].mean(axis=1)
        return normalizeProbabilities(self.marginals_ * np.exp(0.05 * compatibility), self.poolSize)


class LogisticMechanism(BaseMechanism):
    name = "M4"

    def fit(self, X, y, sequences=None):
        self.models_ = []
        for ball in range(1, self.poolSize + 1):
            target = np.asarray(y[:, ball - 1], dtype=int)
            columns = _ballFeatureColumns(X, ball)
            if np.unique(target).size < 2:
                self.models_.append((None, _constantProbability(target), columns))
                continue
            model = make_pipeline(
                SimpleImputer(strategy="median"),
                StandardScaler(),
                LogisticRegression(
                    C=float(self.config["logisticC"]),
                    class_weight="balanced",
                    max_iter=250,
                    random_state=self.randomSeed,
                ),
            )
            model.fit(X[columns], target)
            self.models_.append((model, None, columns))
        return self

    def predictProba(self, X, sequence=None):
        probabilities = []
        for model, constant, columns in self.models_:
            probabilities.append(constant if model is None else model.predict_proba(X[columns])[0, 1])
        return np.asarray(probabilities)


class RandomForestMechanism(BaseMechanism):
    name = "M5"

    def fit(self, X, y, sequences=None):
        settings = self.config["randomForest"]
        self.columns_ = list(X.columns)
        self.model_ = RandomForestClassifier(
            n_estimators=int(settings["nEstimators"]),
            max_depth=int(settings["maxDepth"]),
            min_samples_leaf=int(settings["minSamplesLeaf"]),
            random_state=self.randomSeed,
            n_jobs=1,
        )
        self.model_.fit(X.to_numpy(), np.asarray(y, dtype=int))
        return self

    def predictProba(self, X, sequence=None):
        probabilities = []
        for ball, values_by_row in enumerate(self.model_.predict_proba(X.to_numpy())):
            classes = list(self.model_.classes_[ball])
            values = values_by_row[0]
            probabilities.append(values[classes.index(1)] if 1 in classes else 0.0)
        return np.asarray(probabilities)


class GradientBoostingMechanism(BaseMechanism):
    name = "M6"

    def fit(self, X, y, sequences=None):
        settings = self.config["gradientBoosting"]
        backend = settings["backend"]
        if backend == "lightgbm":
            try:
                from lightgbm import LGBMClassifier
            except ImportError as error:
                raise RuntimeError("M6 requires the selected 'lightgbm' backend") from error
        elif backend != "hist":
            raise ValueError(f"Unknown M6 backend: {backend}")
        self.backend_ = backend
        self.models_ = []
        for ball in range(1, self.poolSize + 1):
            target = np.asarray(y[:, ball - 1], dtype=int)
            columns = _ballFeatureColumns(X, ball)
            if np.unique(target).size < 2:
                self.models_.append((None, _constantProbability(target), columns))
                continue
            if backend == "lightgbm":
                model = LGBMClassifier(
                    n_estimators=int(settings["nEstimators"]),
                    learning_rate=float(settings["learningRate"]),
                    max_depth=int(settings["maxDepth"]),
                    num_leaves=int(settings["numLeaves"]),
                    min_child_samples=int(settings["minChildSamples"]),
                    random_state=self.randomSeed,
                    n_jobs=1,
                    verbosity=-1,
                )
            else:
                model = HistGradientBoostingClassifier(
                    max_iter=int(settings["nEstimators"]),
                    learning_rate=float(settings["learningRate"]),
                    max_depth=int(settings["maxDepth"]),
                    max_leaf_nodes=int(settings["numLeaves"]),
                    min_samples_leaf=int(settings["minChildSamples"]),
                    random_state=self.randomSeed,
                )
            model.fit(X[columns], target)
            self.models_.append((model, None, columns))
        return self

    def predictProba(self, X, sequence=None):
        return np.asarray([
            constant if model is None else model.predict_proba(X[columns])[0, 1]
            for model, constant, columns in self.models_
        ])


class SequenceMechanism(BaseMechanism):
    name = "M7"

    def fit(self, X, y, sequences=None):
        if sequences is None or len(sequences) != len(y):
            raise ValueError("M7 requires one flattened sequence per target")
        settings = self.config["sequenceModel"]
        values = np.asarray(sequences, dtype=float)
        split = max(1, int(len(values) * 0.85))
        if split >= len(values):
            split = len(values) - 1
        if split < 2:
            split = len(values)
        self.scaler_ = StandardScaler()
        train = self.scaler_.fit_transform(values[:split])
        self.model_ = MLPClassifier(
            hidden_layer_sizes=(int(settings["hiddenSize"]),),
            learning_rate_init=float(settings["learningRate"]),
            max_iter=1,
            warm_start=True,
            random_state=self.randomSeed,
        )
        best_loss = np.inf
        best_weights = None
        stale = 0
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ConvergenceWarning)
            for _ in range(int(settings["maxEpochs"])):
                self.model_.fit(train, np.asarray(y[:split], dtype=int))
                if split == len(values):
                    best_weights = (copy.deepcopy(self.model_.coefs_), copy.deepcopy(self.model_.intercepts_))
                    break
                validation = self.scaler_.transform(values[split:])
                prediction = self.model_.predict_proba(validation)
                loss = multiLabelLogLoss(np.asarray(y[split:], dtype=int), prediction)
                if loss < best_loss - 1e-6:
                    best_loss = loss
                    best_weights = (copy.deepcopy(self.model_.coefs_), copy.deepcopy(self.model_.intercepts_))
                    stale = 0
                else:
                    stale += 1
                if stale >= int(settings["patience"]):
                    break
        if best_weights is not None:
            self.model_.coefs_, self.model_.intercepts_ = best_weights
        return self

    def predictProba(self, X, sequence=None):
        if sequence is None:
            raise ValueError("M7 requires a target sequence")
        values = self.scaler_.transform(np.asarray(sequence, dtype=float).reshape(1, -1))
        probabilities = np.asarray(self.model_.predict_proba(values))
        return probabilities.reshape(-1)


class StateSpaceMechanism(BaseMechanism):
    name = "M8"

    def fit(self, X, y, sequences=None):
        settings = self.config["stateSpace"]
        process_noise = float(settings["processNoise"])
        observation_noise = float(settings["observationNoise"])
        base = 6.0 / self.poolSize
        means = np.full(self.poolSize, logit(base), dtype=float)
        variances = np.ones(self.poolSize, dtype=float)
        for row in np.asarray(y, dtype=int):
            variances += process_noise
            predicted = expit(means)
            gradients = predicted * (1 - predicted)
            gains = variances * gradients / (gradients * gradients * variances + observation_noise)
            means += gains * (row - predicted)
            variances *= 1 - gains * gradients
            variances = np.clip(variances, 1e-9, None)
        self.means_ = means
        return self

    def predictProba(self, X, sequence=None):
        return expit(self.means_)


class HierarchicalBayesianMechanism(BaseMechanism):
    name = "M9"

    def fit(self, X, y, sequences=None):
        outcomes = np.asarray(y, dtype=float)
        self.baseProbability_ = 6.0 / self.poolSize
        prior = float(self.config["hierarchyPriorStrength"])
        self.global_ = (outcomes.sum(axis=0) + prior * self.baseProbability_) / (len(y) + prior)
        self.yearModels_ = self._regimeModels(X["draw_year"].to_numpy(), outcomes, prior)
        self.snowballModels_ = self._regimeModels(X["lag_snowball"].to_numpy(), outcomes, prior)
        return self

    def _regimeModels(self, keys, outcomes, prior):
        models = {}
        for key in np.unique(keys):
            mask = keys == key
            counts = outcomes[mask].sum(axis=0)
            models[key] = (counts + prior * self.global_) / (mask.sum() + prior)
        return models

    def predictProba(self, X, sequence=None):
        row = X.iloc[0]
        year = self.yearModels_.get(row["draw_year"], self.global_)
        snowball = self.snowballModels_.get(row["lag_snowball"], self.global_)
        return (self.global_ + year + snowball) / 3


class StatisticalAnomalyMechanism(BaseMechanism):
    name = "M10"

    def fit(self, X, y, sequences=None):
        outcomes = np.asarray(y, dtype=float)
        settings = self.config["anomaly"]
        self.shortWindow_ = min(int(settings["shortWindow"]), len(y))
        self.longWindow_ = min(int(settings["longWindow"]), len(y))
        self.baseProbability_ = 6.0 / self.poolSize
        self.mutualInformation_ = np.zeros(self.poolSize)
        for ball in range(1, self.poolSize + 1):
            target = np.asarray(y[:, ball - 1], dtype=int)
            if np.unique(target).size < 2:
                continue
            columns = [
                column for column in (
                    f"prev_main_{ball}", f"ball_{ball}_rate_10", f"ball_{ball}_gap"
                ) if column in X.columns
            ]
            values = SimpleImputer(strategy="median").fit_transform(X[columns])
            discrete = [column.startswith("prev_main_") for column in columns]
            self.mutualInformation_[ball - 1] = np.sum(mutual_info_classif(
                values,
                target,
                discrete_features=discrete,
                random_state=self.randomSeed,
            ))
        recent = outcomes[-self.shortWindow_:].sum(axis=0)
        expected = self.shortWindow_ * self.baseProbability_
        p_values = np.ones(self.poolSize)
        for ball in range(self.poolSize):
            statistic = (recent[ball] - expected) ** 2 / max(expected, 1e-9)
            p_values[ball] = math.erfc(math.sqrt(statistic / 2))
        order = np.argsort(p_values)
        adjusted = np.empty(self.poolSize)
        running = 1.0
        for rank, index in reversed(list(enumerate(order, start=1))):
            running = min(running, p_values[index] * self.poolSize / rank)
            adjusted[index] = running
        self.evidence_ = -np.log10(np.clip(adjusted, 1e-12, 1.0))
        return self

    def predictProba(self, X, sequence=None):
        row = X.iloc[0]
        short_rates = np.asarray([
            row.get(f"ball_{ball}_rate_10", self.baseProbability_)
            for ball in range(1, self.poolSize + 1)
        ])
        long_rates = np.asarray([
            row.get(f"ball_{ball}_rate_50", self.baseProbability_)
            for ball in range(1, self.poolSize + 1)
        ])
        variance = np.clip(long_rates * (1 - long_rates) / max(self.shortWindow_, 1), 1e-9, None)
        anomalies = (short_rates - long_rates) / np.sqrt(variance)
        information = self.mutualInformation_ / max(self.mutualInformation_.max(), 1e-9)
        adjustment = np.clip(0.03 * anomalies * self.evidence_ * (1 + information), -1.0, 1.0)
        return normalizeProbabilities(self.baseProbability_ * np.exp(adjustment), self.poolSize)


MECHANISM_CLASSES = {
    "M1": DirichletFrequencyMechanism,
    "M2": RenewalHazardMechanism,
    "M3": PairCooccurrenceMechanism,
    "M4": LogisticMechanism,
    "M5": RandomForestMechanism,
    "M6": GradientBoostingMechanism,
    "M7": SequenceMechanism,
    "M8": StateSpaceMechanism,
    "M9": HierarchicalBayesianMechanism,
    "M10": StatisticalAnomalyMechanism,
}


def createMechanism(name, config):
    try:
        mechanism_class = MECHANISM_CLASSES[name]
    except KeyError as error:
        raise ValueError(f"Unknown S4006 mechanism: {name}") from error
    return mechanism_class(config)
