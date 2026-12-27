"""Server time zone: one helper (``TZ`` env, validated, UTC fallback) shared by
billing month maths and every Celery crontab entry."""

from __future__ import annotations

import logging
import os
import subprocess
import sys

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

    # A new interpreter: reloading the module here would leave every other test
    # holding the old ``celery_app``.
    code = "from app.tasks.celery_app import celery_app; print(celery_app.conf.timezone)"
    out = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "TZ": "America/New_York"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.split()[-1] == "America/New_York"
