"""Offline unit and workspace-resolution tests for multi-source ingest.py."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import ingest


def make_source_dir(tmp_path, folder_name, yaml_text=None, program_rel=None):
    src = tmp_path / folder_name
    src.mkdir(parents=True)
    if yaml_text is not None:
        (src / "config.yaml").write_text(yaml_text, encoding="utf-8")
    if program_rel is not None:
        prog = src / program_rel
        prog.parent.mkdir(parents=True, exist_ok=True)
        prog.write_text("# ingest stub\n", encoding="utf-8")
    return src


def test_normalize_source_id_accepts_numeric_and_vs_prefix():
    assert ingest.normalizeSourceId("6003") == "6003"
    assert ingest.normalizeSourceId(" 6007 ") == "6007"
    assert ingest.normalizeSourceId("VS_6003") == "6003"
    assert ingest.normalizeSourceId("vs_6007") == "6007"


@pytest.mark.parametrize("bad_input", ["", "   ", "S6003", "abc", "6003a", "../6003", None])
def test_normalize_source_id_rejects_invalid_values(bad_input):
    with pytest.raises(ValueError, match="invalid --source"):
        ingest.normalizeSourceId(bad_input)


def test_resolve_nested_and_top_level_programs(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "DATA_FUNC_ROOT", tmp_path)
    src_6003 = make_source_dir(
        tmp_path,
        "VS_6003_GetMarketDataToDb",
        yaml_text="Ingest:\n  program_name: 1min/ingest.py\n",
        program_rel="1min/ingest.py",
    )
    src_6007 = make_source_dir(
        tmp_path,
        "VS_6007_GetMarkSixDataToDb",
        yaml_text="Ingest:\n  program_name: F6007_loadMarkSixCsvToDb.py\n",
        program_rel="F6007_loadMarkSixCsvToDb.py",
    )

    assert ingest.resolveIngestProgram("6003") == (src_6003 / "1min" / "ingest.py").resolve()
    assert ingest.resolveIngestProgram("vs_6007") == (src_6007 / "F6007_loadMarkSixCsvToDb.py").resolve()


def test_missing_source_folder_lists_available(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "DATA_FUNC_ROOT", tmp_path)
    make_source_dir(tmp_path, "VS_6003_GetMarketDataToDb")

    with pytest.raises(FileNotFoundError, match="VS_6003_GetMarketDataToDb"):
        ingest.resolveIngestProgram("9999")


def test_ambiguous_source_folders_error(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "DATA_FUNC_ROOT", tmp_path)
    make_source_dir(tmp_path, "VS_6003_First")
    make_source_dir(tmp_path, "VS_6003_Second")

    with pytest.raises(ValueError, match="ambiguous ingestion source"):
        ingest.resolveIngestProgram("6003")


def test_missing_config_yaml_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "DATA_FUNC_ROOT", tmp_path)
    make_source_dir(tmp_path, "VS_6003_GetMarketDataToDb")

    with pytest.raises(FileNotFoundError, match="source configuration file not found"):
        ingest.resolveIngestProgram("6003")


@pytest.mark.parametrize(
    "yaml_text,exc_type,pattern",
    [
        ("Other:\n  key: 1\n", KeyError, "section 'Ingest'"),
        ("Ingest:\n  port: 4002\n", KeyError, "Ingest.program_name"),
        ("Ingest:\n  program_name: '   '\n", KeyError, "Ingest.program_name"),
    ],
)
def test_invalid_config_schema_errors(tmp_path, monkeypatch, yaml_text, exc_type, pattern):
    monkeypatch.setattr(ingest, "DATA_FUNC_ROOT", tmp_path)
    make_source_dir(tmp_path, "VS_6003_GetMarketDataToDb", yaml_text=yaml_text)

    with pytest.raises(exc_type, match=pattern):
        ingest.resolveIngestProgram("6003")


def test_path_traversal_and_missing_program_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "DATA_FUNC_ROOT", tmp_path)
    (tmp_path / "outside.py").write_text("# outside\n", encoding="utf-8")
    make_source_dir(
        tmp_path,
        "VS_6003_GetMarketDataToDb",
        yaml_text="Ingest:\n  program_name: ../outside.py\n",
    )

    with pytest.raises(ValueError, match="escapes source folder"):
        ingest.resolveIngestProgram("6003")

    make_source_dir(
        tmp_path,
        "VS_6008_MissingProg",
        yaml_text="Ingest:\n  program_name: missing.py\n",
    )
    with pytest.raises(FileNotFoundError, match="not found"):
        ingest.resolveIngestProgram("6008")


def test_main_requires_source_argument(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["ingest.py"])
    with pytest.raises(SystemExit) as result:
        ingest.main()
    assert result.value.code == 2


def test_main_runs_resolved_program_and_forwards_extra_args(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "DATA_FUNC_ROOT", tmp_path)
    monkeypatch.setattr(ingest, "ROOT", tmp_path)
    src = make_source_dir(
        tmp_path,
        "VS_6003_GetMarketDataToDb",
        yaml_text="Ingest:\n  program_name: 1min/ingest.py\n",
        program_rel="1min/ingest.py",
    )
    expected_prog = (src / "1min" / "ingest.py").resolve()
    calls = []

    def fake_run(command, cwd):
        calls.append((command, cwd))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(ingest.subprocess, "run", fake_run)
    monkeypatch.setattr(
        sys, "argv", ["ingest.py", "--source", "6003", "--check", "--config", "alt.yaml"]
    )

    with pytest.raises(SystemExit) as result:
        ingest.main()

    assert result.value.code == 0
    assert calls == [
        ([sys.executable, str(expected_prog), "--check", "--config", "alt.yaml"], tmp_path)
    ]


def test_main_relaunches_with_project_python(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "DATA_FUNC_ROOT", tmp_path)
    monkeypatch.setattr(ingest, "ROOT", tmp_path)
    project_python = tmp_path / ".venv" / "Scripts" / "python.exe"
    project_python.parent.mkdir(parents=True)
    project_python.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "global-python.exe"))
    monkeypatch.setattr(sys, "argv", ["ingest.py", "--source", "6003", "--check"])
    calls = []

    def fake_run(command, cwd):
        calls.append((command, cwd))
        return SimpleNamespace(returncode=5)

    monkeypatch.setattr(ingest.subprocess, "run", fake_run)

    with pytest.raises(SystemExit) as result:
        ingest.main()

    assert result.value.code == 5
    assert calls == [
        (
            [
                str(project_python),
                str(Path(ingest.__file__).resolve()),
                "--source",
                "6003",
                "--check",
            ],
            tmp_path,
        )
    ]


def test_main_with_project_python_does_not_relaunch(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest, "DATA_FUNC_ROOT", tmp_path)
    monkeypatch.setattr(ingest, "ROOT", tmp_path)
    project_python = tmp_path / ".venv" / "Scripts" / "python.exe"
    project_python.parent.mkdir(parents=True)
    project_python.write_text("", encoding="utf-8")
    src = make_source_dir(
        tmp_path,
        "VS_6003_GetMarketDataToDb",
        yaml_text="Ingest:\n  program_name: 1min/ingest.py\n",
        program_rel="1min/ingest.py",
    )
    monkeypatch.setattr(sys, "executable", str(project_python))
    monkeypatch.setattr(sys, "argv", ["ingest.py", "--source", "6003"])
    calls = []

    def fake_run(command, cwd):
        calls.append((command, cwd))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(ingest.subprocess, "run", fake_run)

    with pytest.raises(SystemExit) as result:
        ingest.main()

    assert result.value.code == 0
    assert calls == [([str(project_python), str((src / "1min" / "ingest.py").resolve())], tmp_path)]


def test_real_workspace_sources_6003_and_6007_resolve_and_load_configs():
    assert not (ingest.ROOT / "config.yaml").exists()

    prog_6003 = ingest.resolveIngestProgram("6003")
    assert prog_6003 == (
        ingest.DATA_FUNC_ROOT / "VS_6003_GetMarketDataToDb" / "1min" / "ingest.py"
    ).resolve()
    cfg_6003 = ingest.loadSourceIngestConfig(
        ingest.DATA_FUNC_ROOT / "VS_6003_GetMarketDataToDb" / "config.yaml"
    )
    assert cfg_6003["program_name"] == "1min/ingest.py"
    assert cfg_6003["tableName"] == "ticker1Min"

    prog_6007 = ingest.resolveIngestProgram("6007")
    assert prog_6007 == (
        ingest.DATA_FUNC_ROOT
        / "VS_6007_GetMarkSixDataToDb"
        / "F6007_loadMarkSixCsvToDb.py"
    ).resolve()

    spec = importlib.util.spec_from_file_location("f6007_mod", prog_6007)
    f6007_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(f6007_mod)
    cfg_6007 = f6007_mod.loadIngestConfig()
    assert cfg_6007["program_name"] == "F6007_loadMarkSixCsvToDb.py"
    assert cfg_6007["tableName"] == "HKMarkSix"
    assert int(cfg_6007["batchSize"]) == 1000
