"""Fem enkle tests. Kør: .venv/bin/python -m pytest test_app.py -v"""
import importlib
from unittest.mock import MagicMock
import pytest


@pytest.fixture
def apps(monkeypatch):
    # Brug testnøgler og slå fysisk GPIO fra før import af API'et.
    monkeypatch.delenv('SOLENOID_PULSE_SECONDS', raising=False)
    for name in ('PULSE_TOKEN', 'FALL_TOKEN', 'OPERATOR_TOKEN',
                 'DASHBOARD_SECRET', 'DASHBOARD_PASSWORD'):
        monkeypatch.setenv(name, name + 'x' * 40)

    api = importlib.reload(importlib.import_module('api_fysisk_lås'))
    dashboard = importlib.reload(importlib.import_module('dashboard_med_fysisk_lås'))
    return api, dashboard


def test_gyldig_puls(apps):
    api, _ = apps
    data = {'id': '023e1d52-6c84-4166-bdb7-d89102b6796d',
            'device': 'PULSE-01', 'bpm': 74}
    assert api.validate(data)[2] == 74


def test_forkert_enhed(apps):
    api, _ = apps
    data = {'id': '023e1d52-6c84-4166-bdb7-d89102b6796d',
            'device': 'PULSE-02', 'bpm': 74}
    with pytest.raises(ValueError):
        api.validate(data)


def test_api_uden_token(apps):
    api, _ = apps
    response = api.app.test_client().get('/health_data')
    assert response.status_code == 401


def test_dashboard_viser_borger(apps, monkeypatch):
    _, dashboard = apps
    data = {'patient': {'name': 'Test Borger', 'age': 78},
            'pulse': [], 'falls': [], 'locks': []}

    # Erstat API-kaldet med testdata. Ingen rigtig database eller netværk.
    monkeypatch.setattr(dashboard, 'call_api', lambda method, path: data)
    response = dashboard.app.test_client().get(
        '/', auth=('gruppe', dashboard.password))

    assert response.status_code == 200
    assert 'Test Borger' in response.text


def test_solenoid_taender_og_slukker(apps, monkeypatch):
    api, _ = apps
    solenoid = MagicMock()
    database = MagicMock()
    database.__enter__.return_value = database
    vent = MagicMock()

    # Test GPIO-forløbet uden fysisk hardware, ventetid eller database.
    monkeypatch.setattr(api, 'solenoid', solenoid)
    monkeypatch.setattr(api, 'pulse_seconds', 0.1)
    monkeypatch.setattr(api.time, 'sleep', vent)
    monkeypatch.setattr(api, 'database', lambda: database)

    api.lock_busy.acquire()
    api.run_lock(1)

    solenoid.on.assert_called_once_with()
    vent.assert_called_once_with(0.1)
    solenoid.off.assert_called_once_with()
    assert not api.lock_busy.locked()
