"""The `pulsewatch` entry point: settings from the environment, app handed to uvicorn."""

import uvicorn
from fastapi import FastAPI

import pulsewatch.main


def test_run_builds_app_from_env_and_hands_off_to_uvicorn(tmp_path, monkeypatch):
    targets_file = tmp_path / "targets.yaml"
    targets_file.write_text("targets:\n  - name: good\n    url: https://good.test\n")
    monkeypatch.setenv("PULSEWATCH_TARGETS_FILE", str(targets_file))
    monkeypatch.setenv("PULSEWATCH_DB_PATH", str(tmp_path / "m.db"))
    monkeypatch.setenv("PULSEWATCH_HOST", "127.0.0.1")
    monkeypatch.setenv("PULSEWATCH_PORT", "8123")
    captured = {}

    def fake_run(app, host, port):
        captured["app"], captured["host"], captured["port"] = app, host, port

    monkeypatch.setattr(uvicorn, "run", fake_run)
    pulsewatch.main.run()
    assert isinstance(captured["app"], FastAPI)
    assert captured["app"].title == "Pulsewatch"
    assert (captured["host"], captured["port"]) == ("127.0.0.1", 8123)
    # create_app() opens its Storage directly; only the lifespan closes it, and the
    # lifespan never runs since uvicorn.run is faked here instead of actually serving.
    captured["app"].state.storage.close()


def test_startup_logs_which_targets_were_loaded(tmp_path, caplog):
    # Issue #49: a compose stack that silently probed the example file. The first log
    # lines now name the file and every target, so a wrong mount is visible.
    from pulsewatch.api import create_app
    from pulsewatch.config import Settings

    targets_file = tmp_path / "targets.yaml"
    targets_file.write_text(
        "targets:\n  - name: alpha\n    url: https://a.test\n  - name: beta\n    url: https://b.test\n"
    )
    settings = Settings(targets_file=targets_file, db_path=tmp_path / "l.db")
    with caplog.at_level("INFO", logger="pulsewatch.api"):
        app = create_app(settings)
    app.state.storage.close()
    assert f"loaded 2 target(s) from {targets_file}: alpha, beta" in caplog.messages
