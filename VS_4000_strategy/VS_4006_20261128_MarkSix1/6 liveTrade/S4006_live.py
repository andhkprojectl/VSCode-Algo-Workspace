import argparse
import csv
import json
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "2 Strategy"))

from S4006_strategy import loadMarkSixData, strategyS4006


def _positiveInteger(value):
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("value must be a positive integer")
    return parsed


def buildArgumentParser():
    parser = argparse.ArgumentParser(description="Predict Hong Kong Mark Six main-ball selections")
    parser.add_argument("--draw_id", required=True, help="Target draw ID; only earlier draws are used")
    parser.add_argument("--output_num", required=True, type=int, help="Unique numbers per prediction row")
    parser.add_argument("-n", required=True, type=_positiveInteger, help="Number of distinct prediction rows")
    parser.add_argument("--config", help="Optional S4006 YAML configuration path")
    parser.add_argument(
        "--evaluate",
        action="store_true",
        help="Run the configured walk-forward research evaluation instead of prediction",
    )
    return parser


def main(argv=None, strategyFactory=strategyS4006):
    args = buildArgumentParser().parse_args(argv)
    try:
        strategy = strategyFactory(configPath=args.config)
        if args.evaluate:
            report = strategy.evaluateFromData(loadMarkSixData(), args.output_num)
            print(json.dumps(report, indent=2))
            return 0
        rows, diagnostics = strategy.predict(args.draw_id, args.output_num, args.n)
        print(json.dumps(diagnostics, default=str), file=sys.stderr)
        writer = csv.DictWriter(sys.stdout, fieldnames=["rank", "numbers", "ensemble_score"], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        return 0
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
