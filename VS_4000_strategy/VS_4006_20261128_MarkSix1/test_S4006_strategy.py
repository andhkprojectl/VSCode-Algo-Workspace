import math
import sys
from copy import deepcopy
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml


STRATEGY_FOLDER = Path(__file__).resolve().parent
sys.path.insert(0, str(STRATEGY_FOLDER / "2 Strategy"))

from S4006_mechanisms import createMechanism, normalizeProbabilities, optimizeEnsembleWeights
from S4006_strategy import (
    BALL_COLUMNS,
    EnsemblePredictor,
    addDrawFeatures,
    buildTrainingSamples,
    generatePredictions,
    preparePredictionData,
    splitHistoryByDrawId,
    strategyS4006,
    validateMarkSixData,
)


def makeHistory(count=60):
    rows = []
    for index in range(1, count + 1):
        main = [((index + offset * 7) % 49) + 1 for offset in range(6)]
        extra = ((index + 45) % 49) + 1
        rows.append({
            "draw_id": f"2026{index:03d}N",
            "draw_year": 2026,
            "draw_number_in_year": index,
            "draw_date": pd.Timestamp("2026-01-01") + pd.Timedelta(days=index * 3),
            "is_snowball_draw": int(index % 10 == 0),
            **{f"ball_{offset + 1}": value for offset, value in enumerate(main)},
            "extra_ball": extra,
            "total_sales": None if index % 5 == 0 else 1_000_000 + index,
        })
    return pd.DataFrame(rows)


def makeConfig():
    with (STRATEGY_FOLDER / "config.yaml").open(encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    config["Strategy"].update(minTrainDraws=20, sequenceLength=5)
    config["Strategy"]["randomForest"]["nEstimators"] = 5
    config["Strategy"]["gradientBoosting"]["nEstimators"] = 3
    config["Strategy"]["sequenceModel"].update(maxEpochs=3, hiddenSize=8)
    config["Evaluation"].update(oosDraws=20, folds=2, minOosSamples=4)
    return config


def testRequiredFeatureDefinitions():
    frame = makeHistory(2)
    frame.loc[0, BALL_COLUMNS] = [1, 10, 11, 20, 21, 49]
    frame.loc[0, "extra_ball"] = 48
    frame.loc[1, BALL_COLUMNS] = [2, 4, 6, 8, 10, 49]
    frame.loc[1, "extra_ball"] = 48
    result = addDrawFeatures(frame)
    assert result.loc[0, "main_sum"] == 112
    assert result.loc[0, "is_odd"] == 0
    assert result.loc[1, "main_sum"] == 79
    assert result.loc[1, "is_odd"] == 1
    assert result.loc[0, ["num_low", "num_high"]].tolist() == [5, 1]
    assert result.loc[0, list({
        "range1_10": (1, 10), "range11_20": (11, 20), "range21_30": (21, 30),
        "range31_40": (31, 40), "range41_50": (41, 50),
    })].tolist() == [2, 2, 1, 0, 1]
    ranges = ["range1_10", "range11_20", "range21_30", "range31_40", "range41_50"]
    assert result[ranges].sum(axis=1).eq(6).all()


def testValidationPreservesNullableSalesAndSorts():
    frame = makeHistory(3).iloc[::-1]
    result = validateMarkSixData(frame, 49)
    assert result["draw_id"].is_monotonic_increasing
    assert result["total_sales"].isna().sum() == 0
    frame.loc[0, "total_sales"] = None
    assert validateMarkSixData(frame, 49)["total_sales"].isna().sum() == 1


@pytest.mark.parametrize("mutation, message", [
    (lambda frame: frame.loc.__setitem__((0, "draw_id"), frame.loc[1, "draw_id"]), "Duplicate draw_id"),
    (lambda frame: frame.loc.__setitem__((0, "ball_2"), frame.loc[0, "ball_1"]), "Duplicate main ball"),
    (lambda frame: frame.loc.__setitem__((0, "extra_ball"), frame.loc[0, "ball_1"]), "overlaps"),
    (lambda frame: frame.loc.__setitem__((0, "ball_1"), 50), "poolSize=49"),
    (lambda frame: frame.loc.__setitem__((0, "is_snowball_draw"), 2), "0 or 1"),
    (lambda frame: frame.loc.__setitem__((0, "total_sales"), -1), "Invalid total_sales"),
])
def testValidationRejectsInvalidRows(mutation, message):
    frame = makeHistory(3)
    mutation(frame)
    with pytest.raises(ValueError, match=message):
        validateMarkSixData(frame, 49)


def testHistoricalCutoffSealsTargetAndFuture():
    frame = validateMarkSixData(makeHistory(60), 49)
    history, metadata = splitHistoryByDrawId(frame, "2026020N")
    assert history["draw_id"].tolist() == frame["draw_id"].iloc[:19].tolist()
    assert metadata["draw_id"] == "2026020N"
    assert not metadata["isFuture"]


def testFutureCutoffAndAmbiguousId():
    frame = validateMarkSixData(makeHistory(60), 49)
    history, metadata = splitHistoryByDrawId(frame, "2026061N")
    assert len(history) == 60
    assert metadata["isFuture"] and metadata["dateEstimated"]
    with pytest.raises(ValueError, match="Ambiguous cutoff"):
        splitHistoryByDrawId(frame, "2026001Z")
    with pytest.raises(ValueError, match="format"):
        splitHistoryByDrawId(frame, "unknown")


def testSamplesHaveSixLabelsAndPastOnlyLags():
    frame = validateMarkSixData(makeHistory(60), 49)
    X, y, sequences, feature_names = buildTrainingSamples(frame, 49, sequenceLength=5)
    assert X.shape == (59, len(feature_names))
    assert y.shape == (59, 49)
    assert np.all(y.sum(axis=1) == 6)
    assert sequences.shape == (59, 5 * 110)
    first_draw = set(frame.loc[0, BALL_COLUMNS])
    for ball in first_draw:
        assert X.loc[0, f"prev_main_{ball}"] == 1
    assert X.loc[0, "lag_log_sales"] == pytest.approx(np.log1p(frame.loc[0, "total_sales"]))
    assert X.loc[0, "total_sales_missing"] == 0


def testFullHistoryAndTruncatedHistoryTargetFeaturesMatch():
    config = makeConfig()["Strategy"]
    full = validateMarkSixData(makeHistory(60), 49)
    truncated = full.iloc[:20].copy()
    history_a, metadata_a = splitHistoryByDrawId(full, "2026020N")
    history_b, metadata_b = splitHistoryByDrawId(truncated, "2026020N")
    data_a = preparePredictionData(history_a, metadata_a, config)
    data_b = preparePredictionData(history_b, metadata_b, config)
    pd.testing.assert_frame_equal(data_a.X, data_b.X)
    np.testing.assert_array_equal(data_a.y, data_b.y)
    np.testing.assert_array_equal(data_a.targetSequence, data_b.targetSequence)
    pd.testing.assert_frame_equal(data_a.targetX, data_b.targetX)


def testAllTenMechanismContracts():
    full_config = makeConfig()
    frame = validateMarkSixData(makeHistory(60), 49)
    history, metadata = splitHistoryByDrawId(frame, "2026061N")
    data = preparePredictionData(history, metadata, full_config["Strategy"])
    for name in [f"M{number}" for number in range(1, 11)]:
        model = createMechanism(name, full_config["Strategy"])
        model.fit(data.X, data.y, data.sequences)
        probability = normalizeProbabilities(model.predictProba(data.targetX, data.targetSequence), 49)
        assert probability.shape == (49,)
        assert np.isfinite(probability).all()
        assert ((probability > 0) & (probability < 1)).all()
        assert probability.sum() == pytest.approx(6)


def testUnknownMechanismAndBackendFailClearly():
    config = makeConfig()["Strategy"]
    with pytest.raises(ValueError, match="Unknown S4006 mechanism"):
        createMechanism("M99", config)
    config["gradientBoosting"]["backend"] = "missing"
    frame = validateMarkSixData(makeHistory(30), 49)
    X, y, sequences, _ = buildTrainingSamples(frame, 49, sequenceLength=5)
    with pytest.raises(ValueError, match="Unknown M6 backend"):
        createMechanism("M6", config).fit(X, y, sequences)


def testEnsembleOosWeightsAndPrediction():
    full_config = makeConfig()
    full_config["Strategy"]["mechanisms"] = ["M1", "M2", "M8"]
    frame = validateMarkSixData(makeHistory(60), 49)
    X, y, sequences, _ = buildTrainingSamples(frame, 49, sequenceLength=5)
    ensemble = EnsemblePredictor(full_config["Strategy"], full_config["Evaluation"]).fit(X, y, sequences)
    assert ensemble.cvDiagnostics_["oosSampleCount"] == 20
    assert np.all(ensemble.weights_ >= 0)
    assert ensemble.weights_.sum() == pytest.approx(1)
    fold_weights = ensemble.cvDiagnostics_["foldWeights"]
    assert fold_weights[0]["trainingOosDraws"] == 0
    assert list(fold_weights[0]["weights"].values()) == pytest.approx([1 / 3] * 3)
    assert fold_weights[1]["trainingOosDraws"] == 10
    history, metadata = splitHistoryByDrawId(frame, "2026061N")
    prepared = preparePredictionData(history, metadata, full_config["Strategy"])
    probability, pairs, diagnostics = ensemble.predict(prepared.targetX, prepared.targetSequence)
    assert probability.sum() == pytest.approx(6)
    assert pairs.shape == (49, 49)
    assert diagnostics["oosSampleCount"] == 20


def testCandidateGenerationIsUniqueAndDeterministic():
    config = makeConfig()["Strategy"]
    scores = np.linspace(0.01, 0.2, 49)
    pairs = np.zeros((49, 49))
    first = generatePredictions(scores, pairs, 8, 10, 4006, config)
    second = generatePredictions(scores, pairs, 8, 10, 4006, config)
    assert first == second
    assert len(first) == 10
    assert len({row["numbers"] for row in first}) == 10
    for rank, row in enumerate(first, start=1):
        numbers = [int(value) for value in row["numbers"].split(",")]
        assert row["rank"] == rank
        assert numbers == sorted(numbers) and len(set(numbers)) == 8
        assert min(numbers) >= 1 and max(numbers) <= 49
        assert math.isfinite(row["ensemble_score"])


@pytest.mark.parametrize("output_num, rows", [(5, 1), (50, 1), (8, 0), (49, 2)])
def testCandidateArgumentValidation(output_num, rows):
    with pytest.raises(ValueError):
        generatePredictions(np.full(49, 6 / 49), np.zeros((49, 49)), output_num, rows, 1)


def testStrategyPredictionAndDiagnostics():
    config = makeConfig()
    config["Strategy"]["mechanisms"] = ["M1", "M2", "M3"]
    config["Evaluation"]["oosDraws"] = 0
    strategy = strategyS4006(config=config)
    rows, diagnostics = strategy.predictFromData(makeHistory(60), "2026061N", 8, 10)
    assert len(rows) == 10
    assert diagnostics["lastIncludedDrawId"] == "2026060N"
    assert diagnostics["historyDraws"] == 60
    assert diagnostics["targetDrawId"] == "2026061N"


def testWalkForwardEvaluationAndChanceBaseline():
    config = makeConfig()
    config["Strategy"]["mechanisms"] = ["M1", "M2"]
    report = strategyS4006(config=config).evaluateFromData(makeHistory(60), 6, writeReport=False)
    assert report["oosDraws"] == 20
    assert report["verdict"] in {"PREDICTIVE_EDGE", "NO_PREDICTIVE_EDGE"}
    assert report["uniformExpectedMainBallHits"] == pytest.approx(36 / 49)
    assert report["uniformFullContainmentProbability"] == pytest.approx(1 / math.comb(49, 6))
    assert len(report["improvement95PercentInterval"]) == 2


def testNumpyOptimizerFindsBetterMechanism():
    y = np.tile([[0.0, 1.0], [1.0, 0.0]], (50, 1))
    neutral = np.full_like(y, 0.5)
    informative = np.where(y == 1, 0.9, 0.1)
    weights = optimizeEnsembleWeights([neutral, informative], y)
    assert weights.shape == (2,)
    assert np.isfinite(weights).all()
    assert (weights >= 0).all()
    assert weights.sum() == pytest.approx(1)
    assert weights[1] > 0.99
