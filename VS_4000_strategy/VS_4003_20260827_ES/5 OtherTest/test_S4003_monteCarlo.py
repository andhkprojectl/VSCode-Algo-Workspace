"""Offline test for the PRD FR-5 Monte Carlo probability-of-success metric."""

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from S4003_monteCarlo import run_monte_carlo  # noqa: E402


def test_probability_of_success_matches_final_equity_definition():
    init = 1000.0
    pnl = np.array([100.0, -50.0, 25.0])
    mc = run_monte_carlo(pnl, num_runs=2000, init_balance=init, years=1.0, seed=42)

    # success = share of paths with final equity > initial balance (PRD FR-5)
    assert mc['prob_success_pct'] == float(np.mean(mc['final_equity'] > init) * 100.0)
    # every resampled final is >= 1000 + 3*(-50) = 850 > 0 -> no ruin
    assert mc['prob_ruin_pct'] == 0.0
    # some paths end below the initial balance (e.g. all -50 draws), so success
    # is below 100%; success and ruin need not sum to 100%
    assert 0.0 < mc['prob_success_pct'] < 100.0
