import json
from pathlib import Path

import pytest

from tests.test_invoice import write_valid_csv
from vergi_mcp.cli import main
from vergi_mcp.config import Settings, get_settings


def test_valid_csv(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["examples/ornek.csv"]) == 0
    output = capsys.readouterr()
    assert "csv | 1" in output.out
    assert not output.err


def test_mismatch_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--json", "examples/hatali.csv"]) == 1
    output = capsys.readouterr()
    assert not output.err
    finding = json.loads(output.out)["findings"][0]
    assert finding["code"] == "KDV_ARITHMETIC_MISMATCH"
    assert (finding["expected"], finding["actual"]) == ("20.00", "19.00")


def test_mismatch_text(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["examples/hatali.csv"]) == 1
    assert "row[2]/vat_amount KDV_ARITHMETIC_MISMATCH" in capsys.readouterr().out


@pytest.mark.parametrize("path", ["missing.xml", "unsupported.txt"])
def test_bad_input(path: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([path, "--json"]) == 2
    output = capsys.readouterr()
    assert not output.out
    assert json.loads(output.err)["error"]


def test_allowed_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "private.csv"
    write_valid_csv(file)
    monkeypatch.setenv("VERGI_MCP_ALLOWED_INPUT_DIRS", str(Path("examples").resolve()))
    get_settings.cache_clear()
    try:
        assert main([str(file)]) == 2
        output = capsys.readouterr()
        assert "izinli" in output.err
        assert not output.out
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("roots", ["examples;tests", '["examples","tests"]'])
def test_root_formats(roots: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERGI_MCP_ALLOWED_INPUT_DIRS", roots)
    assert Settings().allowed_input_dirs == [Path("examples").resolve(), Path("tests").resolve()]


def test_example_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    content = Path(".env.example").read_bytes()
    monkeypatch.delenv("VERGI_MCP_ALLOWED_INPUT_DIRS", raising=False)
    monkeypatch.chdir(tmp_path)
    Path(".env").write_bytes(content)
    assert Settings().allowed_input_dirs == [tmp_path.resolve()]


def test_invalid_settings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("VERGI_MCP_ALLOWED_INPUT_DIRS", "[invalid")
    get_settings.cache_clear()
    try:
        assert main(["examples/ornek.csv", "--json"]) == 2
        assert "invalid" not in capsys.readouterr().err
    finally:
        get_settings.cache_clear()
