import json
from pathlib import Path

import pytest

from signal_problems import cli
from signal_problems.infrastructure.toronto_open_data import Package
from tests.conftest import SAMPLE_CSV


def test_ingest_command_prints_a_report(
    database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "DATABASE_URL", database_url)

    cli.main(["ingest", "--csv", str(SAMPLE_CSV)])

    out = capsys.readouterr().out
    assert "Rows read:             7" in out
    assert "Duplicate rows:        1" in out
    assert "Malformed rows:        1" in out
    assert "SCARBOROUGH CTR STATIO" in out


def test_requires_a_command() -> None:
    with pytest.raises(SystemExit):
        cli.main([])


def test_missing_file(database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cli, "DATABASE_URL", database_url)
    with pytest.raises(FileNotFoundError):
        cli.main(["ingest", "--csv", str(tmp_path / "missing.csv")])


def test_openapi_command_prints_the_schema(capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(["openapi"])
    schema = json.loads(capsys.readouterr().out)
    assert schema["info"]["title"] == "signal-problems"
    assert "/commute/risk" in schema["paths"]


def test_history_flag_is_passed_to_the_source(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[bool] = []

    class FakeSource:
        def __init__(self, _client: object, *, include_history: bool) -> None:
            created.append(include_history)

        def fetch(self) -> list[object]:
            return []

    monkeypatch.setattr(cli, "DATABASE_URL", database_url)
    monkeypatch.setattr(cli, "TorontoOpenDataSource", FakeSource)
    cli.main(["ingest", "--history"])
    assert created == [True]


def test_model_eval_prints_a_table(
    database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("sklearn", reason="needs the ml dependency group")
    from signal_problems.modeling import experiment, trips  # noqa: PLC0415

    pd = experiment.pd
    report = experiment.Report(
        rows={"train": 10, "validation": 2, "test": 3},
        positive_rate={"train": 0.1, "validation": 0.1, "test": 0.2},
        chosen_iterations=50,
        test=[experiment.Scores("gradient boosting", 0.05, 0.008, 0.66, 0.02)],
        calibration=pd.DataFrame({"predicted": [0.1], "observed": [0.1], "cells": [3]}),
        predictions=pd.DataFrame(columns=["station_id", "date", "hour", "p"]),
    )
    on_trips = trips.TripReport(
        trip_days=712 * 638,
        observed=0.0439,
        predicted=0.0378,
        scores=[experiment.Scores("gradient boosting, cells combined", 0.17, 0.041, 0.70, 0.095)],
        calibration=report.calibration,
        by_length=pd.DataFrame({"predicted": [0.07], "observed": [0.08]}, index=[10]),
    )
    monkeypatch.setattr(cli, "DATABASE_URL", database_url)
    monkeypatch.setattr(experiment, "run", lambda *_: report)
    monkeypatch.setattr(trips, "evaluate", lambda *_, **__: on_trips)
    cli.main(["ingest", "--csv", str(SAMPLE_CSV)])
    capsys.readouterr()

    cli.main(["model-eval"])

    out = capsys.readouterr().out
    assert "| gradient boosting | 0.05000 | 0.008000 | 0.660 | 0.0200 |" in out
    assert "Boosting rounds chosen on 2024: 50" in out
    assert "Whole trips: 712 trips x 638 test days. Delayed: 4.39% observed, 3.78% predicted" in out


def test_train_model_stores_a_forecast(
    database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pytest.importorskip("sklearn", reason="needs the ml dependency group")
    from signal_problems.modeling import forecast  # noqa: PLC0415

    week = forecast.pd.DataFrame(
        {
            "station_id": ["union", "union"],
            "date": forecast.pd.to_datetime(["2026-09-01", "2026-09-02"]),
            "hour": [8, 8],
            "probability": [0.1, 0.2],
        }
    )
    monkeypatch.setattr(cli, "DATABASE_URL", database_url)
    monkeypatch.setattr(forecast, "forecast_week", lambda *_: week)
    cli.main(["train-model"])
    assert "No delays stored yet" in capsys.readouterr().out

    cli.main(["ingest", "--csv", str(SAMPLE_CSV)])
    capsys.readouterr()
    cli.main(["train-model"])

    assert "Stored 2 forecasts for 2026-09-01 – 2026-09-02" in capsys.readouterr().out


def test_ingest_surface_mode_reports_rows_without_a_route(
    database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "DATABASE_URL", database_url)
    cli.main(["ingest", "--mode", "bus", "--csv", str(SAMPLE_CSV.parent / "bus_sample.csv")])

    out = capsys.readouterr().out
    assert "Stored:                2" in out
    assert "No route number:       2" in out
    assert "LINE 1 SHUTTLE" in out
    assert "(empty)" in out


def test_surface_history_reads_that_mode_s_package(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[tuple[bool, str]] = []

    class FakeSource:
        def __init__(self, _client: object, *, include_history: bool, package: Package) -> None:
            created.append((include_history, package.id))

        def fetch(self) -> list[object]:
            return []

    monkeypatch.setattr(cli, "DATABASE_URL", database_url)
    monkeypatch.setattr(cli, "TorontoOpenDataSource", FakeSource)
    cli.main(["ingest", "--mode", "streetcar", "--history"])
    assert created == [(True, "ttc-streetcar-delay-data")]


def test_refresh_imports_every_current_log_then_trains(
    database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    created: list[tuple[bool, str | None]] = []

    class FakeSource:
        def __init__(
            self, _client: object, *, include_history: bool, package: Package | None = None
        ) -> None:
            created.append((include_history, package.id if package else None))

        def fetch(self) -> list[object]:
            return []

    monkeypatch.setattr(cli, "DATABASE_URL", database_url)
    monkeypatch.setattr(cli, "TorontoOpenDataSource", FakeSource)
    monkeypatch.setattr(cli, "run_train_model", lambda: "Stored 0 forecasts")
    cli.main(["refresh"])

    assert created == [
        (False, None),
        (False, "ttc-streetcar-delay-data"),
        (False, "ttc-bus-delay-data"),
    ]
    out = capsys.readouterr().out
    assert out.index("Subway:") < out.index("Streetcar:") < out.index("Bus:")
    assert out.rstrip().endswith("Stored 0 forecasts")
