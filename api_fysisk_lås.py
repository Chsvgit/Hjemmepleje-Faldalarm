"""Pi: modtag målinger, læs historik og styr låsen (GPIO eller simulation)."""
import hmac
import os
import re
import threading
import time
from pathlib import Path
from uuid import UUID

import psycopg
import yaml
from apiflask import APIFlask, HTTPTokenAuth
from flask import request
from psycopg.rows import dict_row

app = APIFlask(__name__, docs_path=None, spec_path=None)
app.config['MAX_CONTENT_LENGTH'] = 4096
auth = HTTPTokenAuth(scheme='Bearer')
tokens = {role: os.environ[name] for role, name in
          [('PULSE-01', 'PULSE_TOKEN'), ('FALL-01', 'FALL_TOKEN'), ('operator', 'OPERATOR_TOKEN')]}
if min(map(len, tokens.values())) < 32 or len(set(tokens.values())) != 3:
    raise ValueError('Brug tre forskellige tokens med mindst 32 tegn')
with Path(__file__).with_name('patient.yml').open(encoding='utf-8') as file:
    patient = yaml.safe_load(file)['patient']
lock_busy = threading.Lock()

# Låsen: GPIO17 (fysisk ben 11) -> MOSFET-gate. 10 kΩ gate->GND holder låsen lukket under boot.
# Uden SOLENOID_PULSE_SECONDS kører simulationen som før.
SOLENOID_GPIO = 17
MAX_PULSE_SECONDS = 10.0
COOLDOWN_SECONDS = 20.0# Justér efter solenoidens datablad
solenoid = None
pulse_seconds = 0.0
last_pulse_end = None
pulse_setting = os.getenv('SOLENOID_PULSE_SECONDS')
if pulse_setting is not None:
    from gpiozero import OutputDevice

    pulse_seconds = float(pulse_setting)
    if not 0 < pulse_seconds <= MAX_PULSE_SECONDS:
        raise ValueError(f'SOLENOID_PULSE_SECONDS skal være over 0 og højst {MAX_PULSE_SECONDS}')
    solenoid = OutputDevice(SOLENOID_GPIO, active_high=True, initial_value=False)


def database():
    return psycopg.connect(os.environ.get('DB_DSN', 'dbname=sundhed_enkel user=iotapp'),
                           row_factory=dict_row, connect_timeout=3,
                           options='-c statement_timeout=5000 -c timezone=UTC')


@auth.verify_token
def verify_token(token):
    for role, secret in tokens.items():
        if hmac.compare_digest(token.encode(), secret.encode()):
            return role


def validate(data):
    if not isinstance(data, dict) or set(data) != {'id', 'device', 'bpm'}:
        raise ValueError('Send id, device og bpm')
    identifier = UUID(str(data['id']))
    device, bpm = data['device'], data['bpm']
    if not isinstance(device, str) or not re.fullmatch(r'(PULSE|FALL)-01', device):
        raise ValueError('Ukendt enhed')
    if device == 'PULSE-01' and bpm is not None and (type(bpm) is not int or not 1 <= bpm <= 300):
        raise ValueError('Puls skal være 1–300 eller null ved ugyldigt signal')
    if device == 'FALL-01' and bpm is not None:
        raise ValueError('Fald sendes med bpm=null')
    return identifier, device, bpm


@app.errorhandler(ValueError)
def invalid(error):
    return {'error': str(error)}, 400


@app.errorhandler(psycopg.Error)
def db_error(error):
    app.logger.error('Databasefejl: %s', type(error).__name__)
    return {'error': 'Databasen er ikke tilgængelig'}, 503


@app.post('/measurement')
@app.auth_required(auth)
def measurement():
    identifier, device, bpm = validate(request.get_json(silent=True))
    if auth.current_user != device:
        return {'error': 'Forkert enhedstoken'}, 403
    with database() as db:
        new = db.execute('INSERT INTO measurements(id, device, bpm) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id',
                         (identifier, device, bpm)).fetchone()
        old = db.execute('SELECT device,bpm FROM measurements WHERE id=%s', (identifier,)).fetchone()
        if old != {'device': device, 'bpm': bpm}:
            return {'error': 'ID findes med andet indhold'}, 409
    return {'status': 'gemt' if new else 'allerede gemt'}, 201 if new else 200


@app.get('/health_data')
@app.auth_required(auth)
def health_data():
    if auth.current_user != 'operator':
        return {'error': 'Kun operatør'}, 403
    with database() as db:
        pulse = db.execute("SELECT * FROM measurements WHERE device='PULSE-01' ORDER BY created_at DESC LIMIT 50").fetchall()
        falls = db.execute("SELECT * FROM measurements WHERE device='FALL-01' ORDER BY created_at DESC LIMIT 50").fetchall()
        locks = db.execute('SELECT * FROM lock_log ORDER BY id DESC LIMIT 10').fetchall()
    for row in pulse + falls + locks:
        row['created_at'] = row['created_at'].isoformat()
        row['id'] = str(row['id'])
    return {'patient': patient, 'pulse': pulse, 'falls': falls, 'locks': locks}


@app.post('/acknowledge/<identifier>')
@app.auth_required(auth)
def acknowledge(identifier):
    if auth.current_user != 'operator':
        return {'error': 'Kun operatør'}, 403
    with database() as db:
        db.execute('CALL acknowledge_fall(%s)', (UUID(identifier),))
    return {'status': 'Kvitteret, hvis alarmen findes'}


def run_lock(log_id):
    global last_pulse_end
    try:
        if solenoid is None:
            time.sleep(1)  # Simulation
            status = 'simulated'
        else:
            try:
                solenoid.on()
                time.sleep(pulse_seconds)
            finally:
                solenoid.off()
                last_pulse_end = time.monotonic()# Slukker også, hvis noget går galt under pulsen
            status = 'pulse_sent'
        with database() as db:
            db.execute('UPDATE lock_log SET status=%s WHERE id=%s', (status, log_id))
    except Exception:
        app.logger.exception('Låseaktivering fejlede; logpost kan stå som running')
    finally:
        lock_busy.release()


@app.post('/open')
@app.auth_required(auth)
def open_lock():
    if auth.current_user != 'operator' or request.remote_addr not in ('127.0.0.1', '::1'):
        return {'error': 'Kun lokal operatør'}, 403
    if not lock_busy.acquire(blocking=False):
        return {'error': 'Låsen er optaget'}, 409
    if solenoid is not None and last_pulse_end is not None:
        wait = COOLDOWN_SECONDS - (time.monotonic() - last_pulse_end)
        if wait > 0:
            lock_busy.release()
            return {'error': f'låsen køler af. Prøv igen om {wait:.0f} s'}, 409
    try:
        with database() as db:
            log_id = db.execute("INSERT INTO lock_log(status) VALUES ('running') RETURNING id").fetchone()['id']
        threading.Thread(target=run_lock, args=(log_id,), daemon=True).start()
    except Exception:
        lock_busy.release()
        raise
    return {'status': 'Simulation startet' if solenoid is None else 'Låsepuls startet'}, 202


if __name__ == '__main__':
    # Én proces: threading.Lock deles ikke mellem flere processer.
    app.run(host='0.0.0.0', port=5000, threaded=True, debug=False)
