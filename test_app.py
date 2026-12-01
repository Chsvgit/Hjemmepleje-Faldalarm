import importlib
import threading
from datetime import datetime, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest


@pytest.fixture
def modules(monkeypatch):
    for name in ('PULSE_TOKEN', 'FALL_TOKEN', 'OPERATOR_TOKEN', 'DASHBOARD_SECRET', 'DASHBOARD_PASSWORD'):
        monkeypatch.setenv(name, name + 'x' * 40)
    api = importlib.reload(importlib.import_module('api'))
    dashboard = importlib.reload(importlib.import_module('dashboard'))
    return api, dashboard


def sample(**changes):
    data = {'id': str(uuid4()), 'device': 'PULSE-01', 'bpm': 74}
    data.update(changes)
    return data


@pytest.mark.parametrize('changes', [dict(bpm=0), dict(bpm=True), dict(bpm='74'),
    dict(device='PULSE-01\n'), dict(device='PULSE-02'), dict(id='bad'), dict(extra=1)])
def test_bad_measurement(modules, changes):
    api, _ = modules
    with pytest.raises(ValueError):
        api.validate(sample(**changes))


def test_valid_and_missing_signal(modules):
    api, _ = modules
    assert api.validate(sample())[2] == 74
    assert api.validate(sample(bpm=None))[2] is None


def test_no_token(modules):
    api, _ = modules
    assert api.app.test_client().get('/health_data').status_code == 401


def test_sensor_cannot_open_lock(modules):
    api, _ = modules
    response = api.app.test_client().post('/open', headers={'Authorization': 'Bearer ' + api.tokens['PULSE-01']})
    assert response.status_code == 403


def test_remote_operator_cannot_open_lock(modules):
    api, _ = modules
    response = api.app.test_client().post('/open', headers={'Authorization': 'Bearer ' + api.tokens['operator']},
                                         environ_overrides={'REMOTE_ADDR': '192.0.2.10'})
    assert response.status_code == 403


def test_busy_lock_rejected(modules):
    api, _ = modules
    api.lock_busy.acquire()
    try:
        response = api.app.test_client().post('/open',headers={'Authorization': 'Bearer ' + api.tokens['operator']})
        assert response.status_code == 409
    finally:
        api.lock_busy.release()


def test_worker_releases_lock_on_error(modules, monkeypatch):
    api, _ = modules
    monkeypatch.setattr(api.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(api, 'database', MagicMock(side_effect=RuntimeError('Testfejl')))
    api.lock_busy.acquire()
    thread = threading.Thread(target=api.simulate_lock, args=(1,))
    thread.start()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert not api.lock_busy.locked()


def test_open_runs_in_background(modules, monkeypatch):
    api, _ = modules
    finish, started = threading.Event(), threading.Event()
    db = MagicMock()
    db.__enter__.return_value = db
    db.execute.return_value.fetchone.return_value = {'id': 1}
    monkeypatch.setattr(api, 'database', lambda: db)
    def wait(seconds):
        started.set()
        finish.wait(timeout=2)
    monkeypatch.setattr(api.time, 'sleep', wait)
    client = api.app.test_client()
    headers = {'Authorization': 'Bearer ' + api.tokens['operator']}
    try:
        assert client.post('/open', headers=headers).status_code == 202
        assert started.wait(timeout=1)
        assert client.post('/open', headers=headers).status_code == 409
    finally:
        finish.set()
        # Vent på at arbejdstråden har frigivet låsen, før monkeypatch fjernes.
        if api.lock_busy.acquire(timeout=2):
            api.lock_busy.release()
        else:
            pytest.fail('Arbejdstråden afsluttede ikke')
    assert any('simulated' in str(call) for call in db.execute.call_args_list)


def test_retry_and_conflict(modules, monkeypatch):
    api, _ = modules
    db = MagicMock()
    db.__enter__.return_value = db
    monkeypatch.setattr(api, 'database', lambda: db)
    client = api.app.test_client()
    headers = {'Authorization': 'Bearer ' + api.tokens['PULSE-01']}
    for previous, expected in [({'device':'PULSE-01','bpm':74},200), ({'device':'PULSE-01','bpm':80},409)]:
        db.execute.return_value.fetchone.side_effect = [None, previous]
        assert client.post('/measurement',headers=headers,json=sample()).status_code == expected


def test_dashboard_and_csrf(modules, monkeypatch):
    _, dashboard = modules
    data = {'patient': {'name':'Demo Borger', 'age':78}, 'falls':[], 'locks':[],
            'pulse':[{'bpm':74,'created_at':datetime.now(timezone.utc).isoformat()}]}
    monkeypatch.setattr(dashboard,'call_api',lambda method,path:data)
    client = dashboard.app.test_client()
    assert client.get('/').status_code == 401
    auth = ('gruppe',dashboard.password)
    page = client.get('/',auth=auth)
    assert page.status_code == 200
    assert 'Demo Borger, 78 år' in page.text
    assert '74' in page.text and 'Plotly.newPlot' in page.text
    assert client.post('/open',auth=auth).status_code == 403


def test_api_unavailable(modules, monkeypatch):
    _, dashboard = modules
    monkeypatch.setattr(dashboard,'call_api',MagicMock(side_effect=dashboard.requests.Timeout()))
    response = dashboard.app.test_client().get('/',auth=('gruppe',dashboard.password))
    assert response.status_code == 503
