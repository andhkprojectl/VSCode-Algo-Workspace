import json
import math
import os
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import mysql.connector
import numpy as np
import pandas as pd
import yaml
from dotenv import load_dotenv

from S4006_mechanisms import (
    createMechanism,
    multiLabelLogLoss,
    normalizeProbabilities,
    optimizeEnsembleWeights,
)


WORKSPACE_ROOT = Path(__file__).resolve().parents[3]
BALL_COLUMNS = [f"ball_{number}" for number in range(1, 7)]
REQUIRED_COLUMNS = [
    "draw_id", "draw_year", "draw_number_in_year", "draw_date",
    "is_snowball_draw", *BALL_COLUMNS, "extra_ball", "total_sales",
]
RANGE_COLUMNS = {
    "range1_10": (1, 10),
    "range11_20": (11, 20),
    "range21_30": (21, 30),
    "range31_40": (31, 40),
    "range41_50": (41, 50),
}


def _loadDbEnv():
    dotenv_path = WORKSPACE_ROOT / "VS_0002_config" / ".env"
    if dotenv_path.exists():
        load_dotenv(dotenv_path=dotenv_path, override=False)


def loadMarkSixData():
    _loadDbEnv()
    connection = mysql.connector.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "ibUser1"),
        password=os.getenv("DB_PASSWORD", ""),
        database=os.getenv("DB_NAME", "IBTradingDb"),
    )
    cursor = connection.cursor()
    try:
        cursor.execute("""
            SELECT draw_id, draw_year, draw_number_in_year, draw_date,
                   is_snowball_draw,
                   ball_1, ball_2, ball_3, ball_4, ball_5, ball_6,
                   extra_ball, total_sales
            FROM HKMarkSix
            ORDER BY draw_date, draw_year, draw_number_in_year, draw_id
        """)
        rows = cursor.fetchall()
    finally:
        cursor.close()
        connection.close()
    return pd.DataFrame(rows, columns=REQUIRED_COLUMNS)


def validateMarkSixData(df, poolSize):
    if df is None or df.empty:
        raise ValueError("HKMarkSix contains no draws")
    missing = [column for column in REQUIRED_COLUMNS if column not in df.columns]
    if missing:
        raise ValueError(f"Missing HKMarkSix columns: {missing}")
    if not isinstance(poolSize, int) or not 6 <= poolSize <= 50:
        raise ValueError("poolSize must be an integer from 6 through 50")

    frame = df.loc[:, REQUIRED_COLUMNS].copy()
    frame["draw_id"] = frame["draw_id"].astype(str).str.strip()
    if (frame["draw_id"] == "").any():
        raise ValueError("draw_id cannot be blank")
    duplicates = frame.loc[frame["draw_id"].duplicated(), "draw_id"].tolist()
    if duplicates:
        raise ValueError(f"Duplicate draw_id values: {duplicates[:5]}")
    try:
        frame["draw_date"] = pd.to_datetime(frame["draw_date"], errors="raise")
    except Exception as error:
        raise ValueError(f"Invalid draw_date: {error}") from error

    integer_columns = [
        "draw_year", "draw_number_in_year", "is_snowball_draw",
        *BALL_COLUMNS, "extra_ball",
    ]
    for column in integer_columns:
        numeric = pd.to_numeric(frame[column], errors="coerce")
        invalid = numeric.isna() | ~np.isfinite(numeric) | numeric.ne(np.floor(numeric))
        if invalid.any():
            draw_id = frame.loc[invalid, "draw_id"].iloc[0]
            raise ValueError(f"Invalid integer at draw_id={draw_id}, column={column}")
        frame[column] = numeric.astype(int)
    sales = pd.to_numeric(frame["total_sales"], errors="coerce")
    originally_missing = frame["total_sales"].isna() | frame["total_sales"].astype(str).str.strip().eq("")
    invalid_sales = ~originally_missing & (
        sales.isna() | ~np.isfinite(sales) | sales.lt(0) | sales.ne(np.floor(sales))
    )
    if invalid_sales.any():
        draw_id = frame.loc[invalid_sales, "draw_id"].iloc[0]
        raise ValueError(f"Invalid total_sales at draw_id={draw_id}")
    frame["total_sales"] = sales.astype("Int64")

    if (frame[["draw_year", "draw_number_in_year"]] <= 0).any().any():
        raise ValueError("draw_year and draw_number_in_year must be positive")
    if not frame["is_snowball_draw"].isin([0, 1]).all():
        raise ValueError("is_snowball_draw must be 0 or 1")
    ball_values = frame[[*BALL_COLUMNS, "extra_ball"]]
    invalid_range = ball_values.lt(1) | ball_values.gt(poolSize)
    if invalid_range.any().any():
        row_index, column = next(iter(np.argwhere(invalid_range.to_numpy())))
        draw_id = frame.iloc[row_index]["draw_id"]
        raise ValueError(
            f"Out-of-range ball at draw_id={draw_id}, column={ball_values.columns[column]}, "
            f"configured poolSize={poolSize}"
        )
    for row in frame.itertuples():
        main = [getattr(row, column) for column in BALL_COLUMNS]
        if len(set(main)) != 6:
            raise ValueError(f"Duplicate main ball at draw_id={row.draw_id}")
        if row.extra_ball in main:
            raise ValueError(f"extra_ball overlaps a main ball at draw_id={row.draw_id}")

    return frame.sort_values(
        ["draw_date", "draw_year", "draw_number_in_year", "draw_id"],
        kind="mergesort",
    ).reset_index(drop=True)


def addDrawFeatures(df):
    frame = df.copy()
    balls = frame[BALL_COLUMNS]
    frame["main_sum"] = balls.sum(axis=1, min_count=6)
    frame["is_odd"] = (frame["main_sum"] % 2).astype("Int64")
    frame["num_low"] = balls.le(24).sum(axis=1)
    frame["num_high"] = balls.gt(24).sum(axis=1)
    for name, (lower, upper) in RANGE_COLUMNS.items():
        frame[name] = (balls.ge(lower) & balls.le(upper)).sum(axis=1)
    frame["main_mean"] = balls.mean(axis=1)
    frame["main_std"] = balls.std(axis=1, ddof=0)
    frame["main_min"] = balls.min(axis=1)
    frame["main_max"] = balls.max(axis=1)
    frame["main_span"] = frame["main_max"] - frame["main_min"]
    sorted_balls = np.sort(balls.to_numpy(dtype=float), axis=1)
    frame["adjacent_gap_mean"] = np.diff(sorted_balls, axis=1).mean(axis=1)
    frame["consecutive_pairs"] = (np.diff(sorted_balls, axis=1) == 1).sum(axis=1)
    return frame


def splitHistoryByDrawId(df, drawId):
    if not isinstance(drawId, str) or not drawId.strip():
        raise ValueError("draw_id must be a non-empty string")
    frame = df.sort_values(
        ["draw_date", "draw_year", "draw_number_in_year", "draw_id"],
        kind="mergesort",
    ).reset_index(drop=True)
    draw_id = drawId.strip()
    matches = frame.index[frame["draw_id"] == draw_id].tolist()
    if matches:
        position = matches[0]
        target = frame.loc[position]
        history = frame.iloc[:position].copy()
        metadata = {
            "draw_id": draw_id,
            "draw_year": int(target["draw_year"]),
            "draw_number_in_year": int(target["draw_number_in_year"]),
            "draw_date": pd.Timestamp(target["draw_date"]),
            "isFuture": False,
            "dateEstimated": False,
        }
        return history, metadata

    match = re.fullmatch(r"(\d{4})(\d{1,3})[A-Za-z]", draw_id)
    if not match:
        raise ValueError(
            f"Unknown draw_id {draw_id!r}; an unseen ID must have YYYY<number><suffix> format"
        )
    year, number = int(match.group(1)), int(match.group(2))
    latest = frame.iloc[-1]
    if (year, number) <= (int(latest["draw_year"]), int(latest["draw_number_in_year"])):
        raise ValueError(f"Ambiguous cutoff: unseen draw_id {draw_id} is not after the latest draw")
    recent_dates = pd.to_datetime(frame["draw_date"].tail(10)).sort_values()
    intervals = recent_dates.diff().dropna().dt.days
    interval = int(intervals.median()) if not intervals.empty else 3
    estimated_date = pd.Timestamp(latest["draw_date"]) + timedelta(days=max(interval, 1))
    return frame.copy(), {
        "draw_id": draw_id,
        "draw_year": year,
        "draw_number_in_year": number,
        "draw_date": estimated_date,
        "isFuture": True,
        "dateEstimated": True,
    }


def _mainIndicators(df, poolSize):
    indicators = np.zeros((len(df), poolSize), dtype=int)
    values = df[BALL_COLUMNS].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float) - 1
    valid = np.isfinite(values).all(axis=1)
    if valid.any():
        rows = np.flatnonzero(valid)
        indicators[rows[:, None], values[valid].astype(int)] = 1
    return indicators


def _extraIndicators(df, poolSize):
    indicators = np.zeros((len(df), poolSize), dtype=int)
    values = pd.to_numeric(df["extra_ball"], errors="coerce").to_numpy(dtype=float) - 1
    valid = np.isfinite(values)
    if valid.any():
        indicators[np.flatnonzero(valid), values[valid].astype(int)] = 1
    return indicators


def buildPredictionFeatures(df, poolSize, rollingWindows=(10, 50, 200)):
    frame = addDrawFeatures(df)
    count = len(frame)
    base = 6.0 / poolSize
    main = _mainIndicators(frame, poolSize)
    extra = _extraIndicators(frame, poolSize)
    values = {}
    values["draw_year"] = frame["draw_year"].astype(float)
    values["draw_number_in_year"] = frame["draw_number_in_year"].astype(float)
    values["draw_number_fraction"] = values["draw_number_in_year"] / 200.0
    day_of_week = pd.to_datetime(frame["draw_date"]).dt.dayofweek.astype(float)
    values["day_of_week_sin"] = np.sin(2 * np.pi * day_of_week / 7)
    values["day_of_week_cos"] = np.cos(2 * np.pi * day_of_week / 7)
    values["days_since_previous"] = pd.to_datetime(frame["draw_date"]).diff().dt.days.fillna(0)
    values["lag_snowball"] = frame["is_snowball_draw"].shift(1).fillna(0).astype(float)
    values["snowball_rate_50"] = frame["is_snowball_draw"].shift(1).rolling(50, min_periods=1).mean().fillna(0)

    sales = pd.to_numeric(frame["total_sales"], errors="coerce").astype(float)
    values["lag_log_sales"] = np.log1p(sales).shift(1)
    values["total_sales_missing"] = sales.shift(1).isna().astype(float)
    values["sales_mean_50"] = np.log1p(sales).shift(1).rolling(50, min_periods=1).mean()

    draw_features = [
        "main_sum", "is_odd", "num_low", "num_high", *RANGE_COLUMNS,
        "main_mean", "main_std", "main_span", "adjacent_gap_mean", "consecutive_pairs",
    ]
    for column in draw_features:
        lagged = pd.to_numeric(frame[column], errors="coerce").shift(1)
        values[f"lag_{column}"] = lagged
        for window in (10, 50):
            values[f"{column}_mean_{window}"] = lagged.rolling(window, min_periods=1).mean()

    main_frame = pd.DataFrame(main, dtype=float)
    for window in rollingWindows:
        rates = main_frame.rolling(window, min_periods=1).mean().shift(1).fillna(base)
        for ball in range(1, poolSize + 1):
            values[f"ball_{ball}_rate_{window}"] = rates[ball - 1].to_numpy()

    gaps = np.zeros((count, poolSize), dtype=float)
    last_seen = np.full(poolSize, -1, dtype=int)
    for row_number, row in enumerate(main):
        gaps[row_number] = np.where(last_seen >= 0, row_number - last_seen, row_number + 1)
        last_seen[row.astype(bool)] = row_number
    for ball in range(1, poolSize + 1):
        values[f"ball_{ball}_gap"] = gaps[:, ball - 1]
        values[f"prev_main_{ball}"] = np.r_[0, main[:-1, ball - 1]]
        values[f"prev_extra_{ball}"] = np.r_[0, extra[:-1, ball - 1]]
    return pd.DataFrame(values, index=frame.index).astype(float)


def buildSequences(df, poolSize, sequenceLength):
    frame = addDrawFeatures(df)
    main = _mainIndicators(frame, poolSize)
    extra = _extraIndicators(frame, poolSize)
    descriptors = frame[[
        "main_sum", "is_odd", "num_low", "num_high", *RANGE_COLUMNS,
        "main_std", "main_span", "consecutive_pairs",
    ]].to_numpy(dtype=float)
    scale = np.array([6 * poolSize / 2, 1, 6, 6, 6, 6, 6, 6, 6, poolSize, poolSize, 6])
    encoded = np.column_stack([main, extra, descriptors / scale])
    width = encoded.shape[1]
    sequences = np.zeros((len(df), sequenceLength * width), dtype=float)
    for target in range(len(df)):
        start = max(0, target - sequenceLength)
        sequence = encoded[start:target].flatten()
        if sequence.size:
            sequences[target, -len(sequence):] = sequence
    return sequences


@dataclass
class PreparedData:
    X: pd.DataFrame
    y: np.ndarray
    sequences: np.ndarray
    targetX: pd.DataFrame
    targetSequence: np.ndarray


def buildTrainingSamples(df, poolSize, rollingWindows=(10, 50, 200), sequenceLength=20):
    features = buildPredictionFeatures(df, poolSize, rollingWindows)
    indicators = _mainIndicators(df, poolSize)
    sequences = buildSequences(df, poolSize, sequenceLength)
    return (
        features.iloc[1:].reset_index(drop=True),
        indicators[1:],
        sequences[1:],
        list(features.columns),
    )


def preparePredictionData(history, targetMetadata, config):
    pool_size = int(config["poolSize"])
    windows = tuple(config["rollingWindows"])
    sequence_length = int(config["sequenceLength"])
    X, y, sequences, _ = buildTrainingSamples(history, pool_size, windows, sequence_length)
    nullable_columns = [*BALL_COLUMNS, "extra_ball", "total_sales"]
    extended_history = history.copy()
    extended_history[nullable_columns] = extended_history[nullable_columns].astype(float)
    target = extended_history.iloc[[0]].copy()
    for column in nullable_columns:
        target[column] = np.nan
    target["draw_id"] = targetMetadata["draw_id"]
    target["draw_year"] = targetMetadata["draw_year"]
    target["draw_number_in_year"] = targetMetadata["draw_number_in_year"]
    target["draw_date"] = targetMetadata["draw_date"]
    target["is_snowball_draw"] = 0
    extended = pd.concat([extended_history, target], ignore_index=True)
    target_features = buildPredictionFeatures(extended, pool_size, windows).iloc[[-1]].reset_index(drop=True)
    target_sequence = buildSequences(extended, pool_size, sequence_length)[-1]
    return PreparedData(X, y, sequences, target_features, target_sequence)


class EnsemblePredictor:
    def __init__(self, strategyConfig, evaluationConfig):
        self.strategyConfig = strategyConfig
        self.evaluationConfig = evaluationConfig
        self.names = list(strategyConfig["mechanisms"])
        if not self.names or len(self.names) != len(set(self.names)):
            raise ValueError("Mechanism names must be non-empty and unique")
        for name in self.names:
            createMechanism(name, strategyConfig)
        self.poolSize = int(strategyConfig["poolSize"])

    def _newMechanism(self, name):
        return createMechanism(name, self.strategyConfig)

    def crossValidate(self, X, y, sequences):
        sample_count = len(y)
        min_train = int(self.strategyConfig["minTrainDraws"])
        requested = int(self.evaluationConfig["oosDraws"])
        available = max(0, sample_count - min_train)
        oos_count = min(requested, available)
        if oos_count <= 0:
            self.weights_ = np.full(len(self.names), 1.0 / len(self.names))
            self.cvDiagnostics_ = {
                "weights": dict(zip(self.names, self.weights_)),
                "mechanisms": {},
                "oosIndices": np.array([], dtype=int),
                "ensembleProbabilities": np.empty((0, self.poolSize)),
                "message": "Insufficient samples for OOS weight learning; equal weights applied",
            }
            return self.cvDiagnostics_

        oos_indices = np.arange(sample_count - oos_count, sample_count)
        folds = max(1, min(int(self.evaluationConfig["folds"]), oos_count))
        predictions = {name: np.full((oos_count, self.poolSize), np.nan) for name in self.names}
        fold_ranges = []
        for fold_indices in np.array_split(oos_indices, folds):
            if len(fold_indices) == 0:
                continue
            train_count = int(fold_indices[0])
            if train_count < min_train:
                continue
            train_positions = np.arange(train_count)
            fold_positions = fold_indices - oos_indices[0]
            fold_ranges.append((int(fold_indices[0]), int(fold_indices[-1])))
            for name in self.names:
                mechanism = self._newMechanism(name)
                mechanism.fit(
                    X.iloc[train_positions],
                    y[train_positions],
                    sequences[train_positions],
                )
                fold_probabilities = []
                for position in fold_indices:
                    fold_probabilities.append(normalizeProbabilities(
                        mechanism.predictProba(X.iloc[[position]], sequences[position]),
                        self.poolSize,
                    ))
                predictions[name][fold_positions] = np.asarray(fold_probabilities)

        valid = np.ones(oos_count, dtype=bool)
        for values in predictions.values():
            valid &= np.isfinite(values).all(axis=1)
        if valid.sum() < int(self.evaluationConfig["minOosSamples"]):
            raise ValueError(
                f"Insufficient complete OOS predictions: {valid.sum()} < "
                f"{self.evaluationConfig['minOosSamples']}"
            )
        oos_y = y[oos_indices[valid]]
        ordered = [predictions[name][valid] for name in self.names]
        valid_indices = oos_indices[valid]
        metric = self.evaluationConfig["metric"]
        minimum_weights = int(self.evaluationConfig["minOosSamples"])
        ensemble = np.empty((len(oos_y), self.poolSize))
        fold_weights = []
        equal_weights = np.full(len(self.names), 1.0 / len(self.names))
        for fold_start, fold_end in fold_ranges:
            current = np.flatnonzero((valid_indices >= fold_start) & (valid_indices <= fold_end))
            previous = np.flatnonzero(valid_indices < fold_start)
            if len(previous) >= minimum_weights:
                weights = optimizeEnsembleWeights(
                    [values[previous] for values in ordered], oos_y[previous], metric
                )
            else:
                weights = equal_weights
            ensemble[current] = np.tensordot(
                weights, np.stack([values[current] for values in ordered]), axes=1
            )
            fold_weights.append({
                "start": fold_start,
                "end": fold_end,
                "trainingOosDraws": int(len(previous)),
                "weights": dict(zip(self.names, weights.tolist())),
            })
        self.weights_ = optimizeEnsembleWeights(ordered, oos_y, metric)
        mechanism_metrics = {}
        for name, values in zip(self.names, ordered):
            mechanism_metrics[name] = {
                "logLoss": multiLabelLogLoss(oos_y, values),
                "brier": float(np.mean((values - oos_y) ** 2)),
            }
        self.cvDiagnostics_ = {
            "weights": dict(zip(self.names, self.weights_.tolist())),
            "foldWeights": fold_weights,
            "mechanisms": mechanism_metrics,
            "oosIndices": valid_indices,
            "ensembleProbabilities": ensemble,
            "ensembleLogLoss": multiLabelLogLoss(oos_y, ensemble),
            "ensembleBrier": float(np.mean((ensemble - oos_y) ** 2)),
            "foldRanges": fold_ranges,
            "oosSampleCount": int(valid.sum()),
        }
        return self.cvDiagnostics_

    def fit(self, X, y, sequences):
        self.crossValidate(X, y, sequences)
        self.models_ = {}
        for name in self.names:
            mechanism = self._newMechanism(name)
            mechanism.fit(X, y, sequences)
            self.models_[name] = mechanism
        return self

    def predict(self, targetX, targetSequence):
        if not hasattr(self, "models_"):
            raise RuntimeError("EnsemblePredictor.fit must be called before predict")
        probabilities = []
        diagnostics = {}
        for name, weight in zip(self.names, self.weights_):
            mechanism = self.models_[name]
            values = normalizeProbabilities(
                mechanism.predictProba(targetX, targetSequence), self.poolSize
            )
            probabilities.append(values)
            diagnostics[name] = {"weight": float(weight), "version": mechanism.version}
        ensemble = normalizeProbabilities(
            np.tensordot(self.weights_, np.stack(probabilities), axes=1), self.poolSize
        )
        pair_scores = (
            self.models_["M3"].pairScores_
            if "M3" in self.models_ else np.zeros((self.poolSize, self.poolSize))
        )
        return ensemble, pair_scores, {
            "mechanisms": diagnostics,
            "oosSampleCount": self.cvDiagnostics_.get("oosSampleCount", 0),
        }


def _candidateScore(selection, probabilities, pairScores, pairWeight, structuralWeight):
    indices = np.asarray(selection, dtype=int) - 1
    score = float(np.log(np.clip(probabilities[indices], 1e-12, None)).sum())
    if len(indices) > 1:
        pair_values = pairScores[np.ix_(indices, indices)]
        score += pairWeight * float(pair_values.sum()) / (len(indices) * (len(indices) - 1))
    odd_count = int(np.sum(np.asarray(selection) % 2))
    low_count = int(np.sum(np.asarray(selection) <= 24))
    structural = ((odd_count - len(selection) / 2) ** 2 / max(len(selection), 1))
    structural += ((low_count - len(selection) * 24 / len(probabilities)) ** 2 / max(len(selection), 1))
    return score - structuralWeight * structural


def generatePredictions(scores, pairScores, outputNum, n, seed, config=None):
    probabilities = np.asarray(scores, dtype=float).reshape(-1)
    pool_size = len(probabilities)
    if not 6 <= outputNum <= pool_size:
        raise ValueError(f"output_num must be from 6 through {pool_size}")
    if not isinstance(n, int) or n < 1:
        raise ValueError("n must be a positive integer")
    possible = math.comb(pool_size, outputNum)
    if n > possible:
        raise ValueError(f"Cannot generate {n} unique rows; only {possible} combinations exist")
    if probabilities.size == 0 or not np.isfinite(probabilities).all() or (probabilities < 0).any():
        raise ValueError("scores must contain finite non-negative values")
    pair_scores = np.asarray(pairScores, dtype=float)
    if pair_scores.shape != (pool_size, pool_size):
        raise ValueError("pairScores has an incompatible shape")
    settings = config or {}
    multiplier = int(settings.get("candidatePoolMultiplier", 30))
    maximum = int(settings.get("maxCandidatePool", 10000))
    pair_weight = float(settings.get("pairWeight", 0.1))
    structural_weight = float(settings.get("structuralWeight", 0.05))
    target_pool = min(possible, max(n, min(maximum, n * multiplier)))
    weights = np.clip(probabilities, 1e-12, None)
    weights /= weights.sum()
    rng = np.random.default_rng(seed)
    candidates = {tuple(sorted((np.argsort(-probabilities, kind="stable")[:outputNum] + 1).tolist()))}
    attempts = 0
    max_attempts = max(1000, target_pool * 100)
    while len(candidates) < target_pool and attempts < max_attempts:
        selection = rng.choice(pool_size, size=outputNum, replace=False, p=weights) + 1
        candidates.add(tuple(sorted(selection.tolist())))
        attempts += 1
    if len(candidates) < n:
        raise RuntimeError(f"Unable to generate {n} distinct prediction rows")
    ranked = sorted(
        candidates,
        key=lambda row: (
            -_candidateScore(row, probabilities, pair_scores, pair_weight, structural_weight),
            row,
        ),
    )[:n]
    return [
        {
            "rank": rank,
            "numbers": ",".join(str(number) for number in row),
            "ensemble_score": _candidateScore(
                row, probabilities, pair_scores, pair_weight, structural_weight
            ),
        }
        for rank, row in enumerate(ranked, start=1)
    ]


def _binaryLossByDraw(yTrue, probabilities):
    clipped = np.clip(probabilities, 1e-12, 1 - 1e-12)
    return -np.mean(
        yTrue * np.log(clipped) + (1 - yTrue) * np.log(1 - clipped), axis=1
    )


def _bootstrapImprovementInterval(improvements, seed, runs=500, blockLength=10):
    if len(improvements) == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    count = len(improvements)
    samples = np.empty(runs)
    block_count = math.ceil(count / blockLength)
    for run in range(runs):
        values = []
        for _ in range(block_count):
            start = int(rng.integers(0, max(1, count - blockLength + 1)))
            values.extend(improvements[start:start + blockLength])
        samples[run] = np.mean(values[:count])
    return tuple(np.percentile(samples, [2.5, 97.5]).tolist())


def loadS4006Config(configPath=None):
    path = Path(configPath) if configPath else Path(__file__).resolve().parent.parent / "config.yaml"
    with path.open("r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle) or {}
    if not isinstance(config, dict):
        raise ValueError("S4006 config must contain a YAML mapping")
    return config


class strategyS4006:
    def __init__(self, config=None, configPath=None):
        self.fullConfig = deepcopy(config) if config is not None else loadS4006Config(configPath)
        if "Strategy" not in self.fullConfig or "Evaluation" not in self.fullConfig:
            raise ValueError("S4006 config requires Strategy and Evaluation sections")
        self.config = self.fullConfig["Strategy"]
        self.evaluationConfig = self.fullConfig["Evaluation"]
        self._validateConfig()

    def _validateConfig(self):
        pool_size = self.config.get("poolSize")
        if not isinstance(pool_size, int) or not 6 <= pool_size <= 50:
            raise ValueError("Strategy.poolSize must be an integer from 6 through 50")
        if self.config.get("lowHighCutoff") != 24:
            raise ValueError("Strategy.lowHighCutoff must be 24")
        if int(self.config.get("minTrainDraws", 0)) < 2:
            raise ValueError("Strategy.minTrainDraws must be at least 2")
        if not self.config.get("rollingWindows") or int(self.config["sequenceLength"]) < 1:
            raise ValueError("rollingWindows and sequenceLength must be positive")
        if not self.config.get("mechanisms"):
            raise ValueError("At least one prediction mechanism must be enabled")
        if self.evaluationConfig.get("metric") not in ("log_loss", "brier"):
            raise ValueError("Evaluation.metric must be log_loss or brier")
        for name in self.config["mechanisms"]:
            createMechanism(name, self.config)

    def predict(self, drawId, outputNum, n):
        return self.predictFromData(loadMarkSixData(), drawId, outputNum, n)

    def predictFromData(self, df, drawId, outputNum, n):
        history_source = validateMarkSixData(df, int(self.config["poolSize"]))
        history, target_metadata = splitHistoryByDrawId(history_source, drawId)
        if len(history) - 1 < int(self.config["minTrainDraws"]):
            raise ValueError(
                f"Insufficient history for {drawId}: {len(history)} completed draws, "
                f"minimum required is {self.config['minTrainDraws'] + 1}"
            )
        prepared = preparePredictionData(history, target_metadata, self.config)
        ensemble = EnsemblePredictor(self.config, self.evaluationConfig)
        ensemble.fit(prepared.X, prepared.y, prepared.sequences)
        scores, pair_scores, diagnostics = ensemble.predict(
            prepared.targetX, prepared.targetSequence
        )
        rows = generatePredictions(
            scores,
            pair_scores,
            outputNum,
            n,
            int(self.config["randomSeed"]),
            self.config,
        )
        diagnostics.update({
            "targetDrawId": drawId,
            "lastIncludedDrawId": history.iloc[-1]["draw_id"],
            "lastIncludedDrawDate": pd.Timestamp(history.iloc[-1]["draw_date"]).date().isoformat(),
            "historyDraws": len(history),
            "trainingSamples": len(prepared.y),
            "poolSize": self.config["poolSize"],
            "seed": self.config["randomSeed"],
            "targetDateEstimated": target_metadata["dateEstimated"],
        })
        return rows, diagnostics

    def evaluateFromData(self, df, outputNum=6, writeReport=True):
        frame = validateMarkSixData(df, int(self.config["poolSize"]))
        X, y, sequences, feature_names = buildTrainingSamples(
            frame,
            int(self.config["poolSize"]),
            tuple(self.config["rollingWindows"]),
            int(self.config["sequenceLength"]),
        )
        if len(y) < int(self.config["minTrainDraws"]) + int(self.evaluationConfig["minOosSamples"]):
            raise ValueError("Insufficient history for the configured walk-forward evaluation")
        ensemble = EnsemblePredictor(self.config, self.evaluationConfig)
        diagnostics = ensemble.crossValidate(X, y, sequences)
        indices = diagnostics["oosIndices"]
        probabilities = diagnostics["ensembleProbabilities"]
        actual = y[indices]
        uniform = np.full_like(probabilities, 6.0 / int(self.config["poolSize"]))
        improvements = _binaryLossByDraw(actual, uniform) - _binaryLossByDraw(actual, probabilities)
        interval = _bootstrapImprovementInterval(
            improvements, int(self.config["randomSeed"])
        )
        output_num = int(outputNum)
        if not 6 <= output_num <= int(self.config["poolSize"]):
            raise ValueError("outputNum is outside the configured pool")
        hit_counts = []
        exact_matches = 0
        first_prize_lines = 0
        second_prize_lines = 0
        from itertools import combinations
        for sample_index, probability in zip(indices, probabilities):
            selection = set((np.argsort(-probability, kind="stable")[:output_num] + 1).tolist())
            draw_row = frame.iloc[int(sample_index) + 1]
            main = {int(draw_row[column]) for column in BALL_COLUMNS}
            extra = int(draw_row["extra_ball"])
            hits = len(selection & main)
            hit_counts.append(hits)
            exact_matches += int(hits == 6)
            for line in combinations(sorted(selection), 6):
                line_set = set(line)
                line_hits = len(line_set & main)
                first_prize_lines += int(line_hits == 6)
                second_prize_lines += int(line_hits == 5 and extra in line_set)
        pool_size = int(self.config["poolSize"])
        report = {
            "strategy": "S4006",
            "verdict": "PREDICTIVE_EDGE" if interval[0] > 0 else "NO_PREDICTIVE_EDGE",
            "metric": "multi-label log loss improvement versus uniform",
            "oosDraws": int(len(indices)),
            "historyDraws": len(frame),
            "featureCount": len(feature_names),
            "ensembleLogLoss": diagnostics["ensembleLogLoss"],
            "uniformLogLoss": multiLabelLogLoss(actual, uniform),
            "meanLogLossImprovement": float(improvements.mean()),
            "improvement95PercentInterval": interval,
            "ensembleBrier": diagnostics["ensembleBrier"],
            "uniformBrier": float(np.mean((uniform - actual) ** 2)),
            "mechanisms": diagnostics["mechanisms"],
            "weights": diagnostics["weights"],
            "foldRanges": diagnostics["foldRanges"],
            "foldWeights": diagnostics["foldWeights"],
            "ensembleWeightProtocol": "Each OOS fold uses equal weights or weights optimized only on earlier OOS folds; final weights are used only for the next target.",
            "outputNum": output_num,
            "meanMainBallHits": float(np.mean(hit_counts)),
            "uniformExpectedMainBallHits": 6.0 * output_num / pool_size,
            "exactSixOrFullContainmentRate": float(np.mean(np.asarray(hit_counts) == 6)),
            "uniformFullContainmentProbability": math.comb(output_num, 6) / math.comb(pool_size, 6),
            "firstPrizeLines": first_prize_lines,
            "secondPrizeLines": second_prize_lines,
            "multipleTestingNote": "Model, window and hyperparameter comparisons must be included when interpreting this research result.",
        }
        if writeReport:
            output_folder = Path(self.evaluationConfig["outputFolder"])
            output_folder.mkdir(parents=True, exist_ok=True)
            report_path = output_folder / "S4006_walkforward_report.json"
            report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            report["reportPath"] = str(report_path)
        return report
