from pathlib import Path

from him_workbench import paths


def test_env_var_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("HIM_WORKBENCH_ROOT", str(tmp_path))
    assert paths.repo_root() == tmp_path.resolve()


def test_root_holds_the_repo_folders(monkeypatch):
    monkeypatch.delenv("HIM_WORKBENCH_ROOT", raising=False)
    root = paths.repo_root()
    assert (root / "pyproject.toml").is_file()
    assert (root / "data").is_dir()


def test_installed_copy_falls_back_to_cwd(monkeypatch, tmp_path):
    monkeypatch.delenv("HIM_WORKBENCH_ROOT", raising=False)
    fake = tmp_path / "site-packages" / "him_workbench" / "paths.py"
    fake.parent.mkdir(parents=True)
    monkeypatch.setattr(paths, "__file__", str(fake))
    monkeypatch.chdir(tmp_path)
    assert paths.repo_root() == Path(tmp_path).resolve()
