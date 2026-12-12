"""Server time zone: one helper (``TZ`` env, validated, UTC fallback) shared by
billing month maths and every Celery crontab entry."""

from __future__ import annotations

import logging

from celery.schedules import crontab

from app.services import billing
from app.services.tz import server_tz, server_tz_name
from app.tasks.celery_app import celery_app


def test_server_tz_reads_env(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    assert server_tz_name() == "America/New_York"
    assert str(server_tz()) == "America/New_York"


def test_server_tz_falls_back_to_utc_with_warning(monkeypatch, caplog):
    for bad in ("Not/AZone", "../etc/passwd"):
        monkeypatch.setenv("TZ", bad)
        with caplog.at_level(logging.WARNING):
            assert server_tz_name() == "UTC"
    assert "TZ" in caplog.text
    monkeypatch.delenv("TZ")
    assert server_tz_name() == "UTC"
    monkeypatch.setenv("TZ", "")
    assert server_tz_name() == "UTC"


def test_billing_uses_shared_helper(monkeypatch):
    monkeypatch.setenv("TZ", "Pacific/Auckland")
    assert str(billing._local_tz()) == "Pacific/Auckland"


def test_celery_runs_crontabs_in_server_zone_keeping_utc_timestamps():
    assert celery_app.conf.enable_utc is True
    assert celery_app.conf.timezone == server_tz_name()
    assert str(celery_app.timezone) == server_tz_name()
    # a crontab bound to the app evaluates in that zone
    assert str(crontab(hour=4, minute=10, app=celery_app).tz) == server_tz_name()


def test_celery_zone_follows_tz_env_at_import(monkeypatch):
    import importlib

    import app.tasks.celery_app as mod

    monkeypatch.setenv("TZ", "America/New_York")
    try:
        importlib.reload(mod)
        assert mod.celery_app.conf.timezone == "America/New_York"
    finally:
        monkeypatch.undo()
        importlib.reload(mod)
