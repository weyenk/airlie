"""An eval task materialized into a real git checkout, then graded by running its command."""

from pathlib import Path

from airlie.evals import load_task, materialize


def test_load_and_materialize_eval_task(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    task = load_task(root / "evals" / "tasks" / "lang_detect.yaml")
    assert task.id == "lang_detect" and task.run_cmd.startswith("python")
    repo = materialize(task, tmp_path / "work")
    assert (repo / "pyproject.toml").is_file() and (repo / ".git").is_dir()
    assert not any(
        p.name == "hidden_tests" for p in repo.iterdir()
    )  # hidden tests are not in the agent's repo
    graded = task.grade(repo)
    # nothing implemented yet, so the grader sees an import error
    assert graded.passed is False and "langdetect" in graded.output
