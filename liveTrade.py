"""
liveTrade.py
============
Wrapper for live trade mode (TASKS.md T7.6/T8.3).

CLI arguments: --strategy <id>  (e.g. S4003, S4007)
Runs the live trade file with folder prefix <id> under VS_4000_strategy.
For S4003 and S4007, `python liveTrade.py --strategy <id>` explicitly runs
`<folder>/6 liveTrade/<id>_liveRF.py`; a missing RF file is an error and never
falls back to a base `*_live.py` program.

Any extra arguments are forwarded to the strategy live trade program.
When launched outside the workspace virtual environment, the wrapper re-runs
itself with the workspace `.venv` Python before loading strategy dependencies.
"""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STRATEGY_ROOT = ROOT / "VS_4000_strategy"
MODE_FOLDER = "6 liveTrade"
FILE_SUFFIX = "_live.py"
EXPLICIT_RF_STRATEGIES = ("S4003", "S4007")


def findProjectPython():
    """Return the workspace virtual-environment Python, if present."""
    candidates = (
        ROOT / ".venv" / "Scripts" / "python.exe",
        ROOT / ".venv" / "bin" / "python",
    )
    return next((path for path in candidates if path.is_file()), None)


def isCurrentPython(python_path):
    """Return whether python_path is the interpreter running this wrapper."""
    try:
        return Path(sys.executable).samefile(python_path)
    except OSError:
        return Path(sys.executable).resolve() == python_path.resolve()


def normalizeStrategyId(raw):
    """'s4003' / '4003' -> 'S4003'."""
    sid = str(raw).strip().upper()
    if not sid.startswith("S"):
        sid = "S" + sid
    return sid


def findStrategyProgram(strategy_id):
    """Locate the strategy's live program, with explicit RF dispatch for S4003/S4007."""
    sid = normalizeStrategyId(strategy_id)
    num = sid[1:]
    candidates = sorted(STRATEGY_ROOT.glob(f"VS_{num}_*"))
    if not candidates:
        available = sorted(
            p.name for p in STRATEGY_ROOT.glob("VS_*") if p.is_dir())
        raise FileNotFoundError(
            f"no strategy folder VS_{num}_* under {STRATEGY_ROOT}. "
            f"available: {available}")
    strategy_dir = candidates[0]
    mode_dir = strategy_dir / MODE_FOLDER
    if sid in EXPLICIT_RF_STRATEGIES:
        rf_program = mode_dir / f"{sid}_liveRF.py"
        if rf_program.exists():
            return rf_program
        raise FileNotFoundError(
            f"required RF live trade program {rf_program} not found; "
            f"a base {sid}_live.py program will not be used as a fallback")
    exact = mode_dir / f"{sid}{FILE_SUFFIX}"
    if exact.exists():
        return exact
    matches = sorted(mode_dir.glob(f"{sid}_*.py"))
    if matches:
        return matches[0]
    raise FileNotFoundError(
        f"no live trade program {sid}{FILE_SUFFIX} under {mode_dir}")


def main():
    ap = argparse.ArgumentParser(
        description="Live trade wrapper (TASKS.md T7.6). Extra args are "
                    "forwarded to the strategy live trade program.")
    ap.add_argument("--strategy", required=True,
                    help="strategy id, e.g. S4003")
    args, extra = ap.parse_known_args()
    project_python = findProjectPython()
    if project_python is not None and not isCurrentPython(project_python):
        print(f"liveTrade.py: switching to project Python {project_python}")
        rs = subprocess.run(
            [str(project_python), str(Path(__file__).resolve()), *sys.argv[1:]],
            cwd=ROOT)
        sys.exit(rs.returncode)
    try:
        program = findStrategyProgram(args.strategy)
    except FileNotFoundError as e:
        print(f"liveTrade.py: error: {e}", file=sys.stderr)
        sys.exit(2)
    print(f"liveTrade.py: running {program}")
    rs = subprocess.run([sys.executable, str(program), *extra], cwd=ROOT)
    sys.exit(rs.returncode)


if __name__ == "__main__":
    main()
