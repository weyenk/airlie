"""scripts/run_layer.py: one pyramid layer per run; an empty layer passes, a bad name is an error."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "run_layer.py"
spec = importlib.util.spec_from_file_location("run_layer", SCRIPT)
assert spec and spec.loader
rl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rl)


def test_the_layers_are_the_pyramid_lowest_first() -> None:
    assert rl.LAYERS == (
        "unit",
        "functional",
        "contract",
        "integration",
        "e2e",
        "journey",
        "performance",
        "security",
    )


def test_a_layer_has_tests_only_when_a_test_file_exists_below_it(tmp_path: Path) -> None:
    layer = tmp_path / "functional"
    assert rl.has_tests(layer) is False  # no directory
    layer.mkdir()
    (layer / "helpers.py").write_text("")
    assert rl.has_tests(layer) is False  # no test_*.py
    (layer / "deep").mkdir()
    (layer / "deep" / "test_x.py").write_text("def test_x(): ...\n")
    assert rl.has_tests(layer) is True


def test_an_unknown_or_missing_layer_is_a_usage_error(capsys) -> None:  # type: ignore[no-untyped-def]
    assert rl.main([]) == 2
    assert rl.main(["smoke"]) == 2
    assert "usage: run_layer.py" in capsys.readouterr().err


def test_an_empty_layer_succeeds_and_says_so(tmp_path: Path, monkeypatch, capsys) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(rl, "ROOT", tmp_path)
    assert rl.main(["contract"]) == 0
    assert "no contract tests yet (tests/contract/)" in capsys.readouterr().out


def test_a_populated_layer_runs_pytest_on_its_directory_and_passes_the_exit_code_through(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    layer = tmp_path / "tests" / "integration"
    layer.mkdir(parents=True)
    (layer / "test_ok.py").write_text("def test_ok():\n    assert True\n")
    monkeypatch.setattr(rl, "ROOT", tmp_path)
    assert rl.main(["integration", "-q", "-p", "no:cacheprovider", "-o", "addopts="]) == 0
    (layer / "test_bad.py").write_text("def test_bad():\n    assert False\n")
    assert rl.main(["integration", "-q", "-p", "no:cacheprovider", "-o", "addopts="]) == 1


@pytest.mark.parametrize("layer", ["unit", "security"])
def test_every_layer_name_is_accepted(layer: str, tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(rl, "ROOT", tmp_path)
    assert rl.main([layer]) == 0


def _ran(layer: str, args: list[str], tmp_path: Path, monkeypatch) -> list[str]:  # type: ignore[no-untyped-def]
    (tmp_path / "tests" / layer).mkdir(parents=True)
    (tmp_path / "tests" / layer / "test_x.py").write_text("")
    monkeypatch.setattr(rl, "ROOT", tmp_path)
    ran: list[list[str]] = []

    def fake_run(cmd: list[str], **_: object) -> object:
        ran.append(cmd)
        return type("Done", (), {"returncode": 0})()

    monkeypatch.setattr(rl.subprocess, "run", fake_run)
    assert rl.main([layer, *args]) == 0
    return ran[0]


def test_the_unit_layer_runs_under_xdist_like_the_agents_md_gate(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    cmd = _ran("unit", [], tmp_path, monkeypatch)
    assert cmd[-4:] == ["-n", "auto", "--maxprocesses", "8"]


def test_pytest_args_come_after_the_xdist_defaults_so_they_win(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    cmd = _ran("unit", ["-n", "0"], tmp_path, monkeypatch)
    assert cmd[-6:] == ["-n", "auto", "--maxprocesses", "8", "-n", "0"]


def test_the_integration_layer_runs_under_xdist_with_a_ci_safe_worker_cap(
    tmp_path: Path, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    cmd = _ran("integration", [], tmp_path, monkeypatch)
    assert cmd[-4:] == ["-n", "auto", "--maxprocesses", "4"]


def test_functional_and_contract_layers_run_serially(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    for layer in ("functional", "contract"):
        cmd = _ran(layer, ["-q"], tmp_path, monkeypatch)
        assert "-n" not in cmd


def test_pytest_runs_with_the_checkout_src_on_pythonpath(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # The test image's editable airlie install points at the path the image was built
    # at (/src/src, the local mount point); a checkout anywhere else — Woodpecker mounts
    # it at /woodpecker/src — imports nothing unless the layer puts its own src first.
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "tests" / "unit" / "test_x.py").write_text("")
    monkeypatch.setattr(rl, "ROOT", tmp_path)
    seen: dict[str, object] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> object:
        seen.update(kwargs)
        return type("Done", (), {"returncode": 0})()

    monkeypatch.setattr(rl.subprocess, "run", fake_run)
    assert rl.main(["unit"]) == 0
    env = seen["env"]
    assert isinstance(env, dict)
    assert str(tmp_path / "src") in env["PYTHONPATH"].split(os.pathsep)  # type: ignore[union-attr]
