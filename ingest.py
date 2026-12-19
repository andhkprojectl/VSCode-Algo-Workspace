"""
ingest.py
=========
Multi-source wrapper for data ingestion mode (TASKS.md T7.1).

CLI arguments: --source <number>  (e.g. 6003, 6007)
Resolves subfolder `VS_0006_dataFunc/VS_<number>_<desc>/`, reads its
`config.yaml` section `Ingest.program_name`, and executes that program.

Examples:
  python ingest.py --source 6003
  python ingest.py --source 6003 --check
  python ingest.py --source 6007

Any extra arguments are forwarded to the resolved ingestion program.
When launched outside the workspace virtual environment, the wrapper re-runs
itself with the workspace `.venv` Python before importing third-party packages.
"""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_FUNC_ROOT = ROOT / "VS_0006_dataFunc"
CONFIG_FILENAME = "config.yaml"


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


def normalizeSourceId(raw):
    """Normalize '6003' or 'VS_6003' (case-insensitive) -> '6003'."""
    text = str(raw if raw is not None else "").strip()
    if text.upper().startswith("VS_"):
        text = text[3:].strip()
    if not text or not text.isdigit():
        raise ValueError(
            f"invalid --source '{raw}': expected middle folder number "
            f"(e.g. 6003 for VS_6003_<desc>)"
        )
    return text


def findSourceFolder(source_id):
    """Locate VS_<number>_* directory under VS_0006_dataFunc."""
    num = normalizeSourceId(source_id)
    candidates = sorted(
        p for p in DATA_FUNC_ROOT.glob(f"VS_{num}_*") if p.is_dir()
    )
    if not candidates:
        available = sorted(
            p.name for p in DATA_FUNC_ROOT.glob("VS_*") if p.is_dir()
        )
        raise FileNotFoundError(
            f"no ingestion source folder VS_{num}_* under {DATA_FUNC_ROOT}. "
            f"available: {available}"
        )
    if len(candidates) > 1:
        names = [p.name for p in candidates]
        raise ValueError(
            f"ambiguous ingestion source VS_{num}_* under {DATA_FUNC_ROOT}: {names}"
        )
    return candidates[0]


def loadSourceIngestConfig(config_path):
    """Load and validate the `Ingest` mapping from a source subfolder config.yaml."""
    if not config_path.is_file():
        raise FileNotFoundError(
            f"source configuration file not found: {config_path}"
        )
    import yaml

    with open(config_path, encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("Ingest"), dict):
        raise KeyError(
            f"section 'Ingest' mapping not found in {config_path}"
        )
    return data["Ingest"]


def resolveIngestProgram(source_id):
    """Resolve the target Python script configured in VS_<number>_<desc>/config.yaml."""
    source_dir = findSourceFolder(source_id)
    config_path = source_dir / CONFIG_FILENAME
    ingest_cfg = loadSourceIngestConfig(config_path)
    program_name = ingest_cfg.get("program_name")
    if not isinstance(program_name, str) or not program_name.strip():
        raise KeyError(
            f"missing or empty 'Ingest.program_name' in {config_path}"
        )
    rel_prog = Path(program_name.strip())
    if rel_prog.is_absolute():
        raise ValueError(
            f"'Ingest.program_name' in {config_path} must be relative to "
            f"{source_dir}, got '{program_name}'"
        )
    resolved_source = source_dir.resolve()
    program_path = (source_dir / rel_prog).resolve()
    if not program_path.is_relative_to(resolved_source) or program_path == resolved_source:
        raise ValueError(
            f"'Ingest.program_name' ('{program_name}') in {config_path} "
            f"escapes source folder {source_dir}"
        )
    if not program_path.is_file():
        raise FileNotFoundError(
            f"ingest program '{program_name}' configured in {config_path} "
            f"not found: {program_path}"
        )
    return program_path


def main():
    ap = argparse.ArgumentParser(
        description="Multi-source data ingestion wrapper (TASKS.md T7.1). "
                    "Extra args are forwarded to the source ingestion program."
    )
    ap.add_argument(
        "--source",
        required=True,
        help="source folder number under VS_0006_dataFunc/VS_<number>_<desc>, e.g. 6003",
    )
    args, extra = ap.parse_known_args()

    project_python = findProjectPython()
    if project_python is not None and not isCurrentPython(project_python):
        print(f"ingest.py: switching to project Python {project_python}")
        rs = subprocess.run(
            [str(project_python), str(Path(__file__).resolve()), *sys.argv[1:]],
            cwd=ROOT,
        )
        sys.exit(rs.returncode)

    try:
        program = resolveIngestProgram(args.source)
    except (FileNotFoundError, ValueError, KeyError) as exc:
        print(f"ingest.py: error: {exc}", file=sys.stderr)
        sys.exit(2)

    print(f"ingest.py: running {program}")
    rs = subprocess.run([sys.executable, str(program), *extra], cwd=ROOT)
    sys.exit(rs.returncode)


if __name__ == "__main__":
    main()
