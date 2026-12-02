"""Pi: lille webside, der bruger requests til at hente API-data."""
import hmac
import json
import os
from datetime import datetime, timezone, timedelta
import secrets

import plotly.graph_objects as go
import requests
from flask import Flask, Response, flash, redirect, render_template, request, session
from plotly.offline import get_plotlyjs

app = Flask(__name__)
app.secret_key = os.environ['DASHBOARD_SECRET']
password = os.environ['DASHBOARD_PASSWORD']
if len(app.secret_key) < 32 or len(password) < 12:
    raise ValueError('Sessionsnøgle skal være mindst 32 tegn; adgangskode mindst 12')
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Strict')

CET = timezone(timedelta(hours=1), name='CET')

def to_cet(value):
    return datetime.fromisoformat(value).astimezone(CET)

@app.template_filter('cet')
def format_cet(value):
    return to_cet(value).strftime('%d-%m-%Y %H:%M:%S CET')

def call_api(method, path):
    response = requests.request(method, 'http://127.0.0.1:5000' + path,
        headers={'Authorization': 'Bearer ' + os.environ['OPERATOR_TOKEN']}, timeout=5)
    response.raise_for_status()
    return response.json()

@app.before_request
def protect():
    login = request.authorization
    if not (login and login.type == 'basic' and login.username == 'gruppe'
            and hmac.compare_digest((login.password or '').encode(), password.encode())):
        return Response('Login kræves', 401, {'WWW-Authenticate': 'Basic realm="Sundhedsapp"'})
    if 'csrf' not in session:
        session['csrf'] = secrets.token_hex(16)
    if request.method == 'POST' and not hmac.compare_digest(session['csrf'], request.form.get('csrf', '')):
        return 'Ugyldig formular', 403

@app.after_request
def no_cache(response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Frame-Options'] = 'DENY'
    return response

@app.get('/')
def index():
    try:
        data = call_api('GET', '/health_data')
    except requests.RequestException:
        return ( 'Prøv at opdatere siden.',
            503
        )

    rows = list(reversed(data['pulse']))

    figure = go.Figure(go.Scatter(
        x=[
            to_cet(row['created_at']).strftime('%Y-%m-%d %H:%M:%S')
            for row in rows
        ],
        y=[row['bpm'] for row in rows],
        mode='lines+markers',
        connectgaps=False
    ))

    figure.update_layout(
        xaxis_title='Modtaget (CET)',
        yaxis_title='Puls (slag/min)',
        template='plotly_white'
    )

    return render_template(
        'index.html',
        data=data,
        graph=json.loads(figure.to_json())
    )

@app.get('/plotly.js')
def plotly_js():
    return Response(get_plotlyjs(), mimetype='application/javascript')

@app.post('/open')
def open_lock():
    try:
        flash(call_api('POST', '/open')['status'])
    except requests.HTTPError as error:
        if error.response is not None and error.response.status_code == 409:
            try:
                flash(error.response.json()['Låsen køler af. Prøv igen når du tør'])
            except (ValueError, KeyError, TypeError):
                flash('Låsen er optaget. Vent et øjeblik, og prøv igen.')
        else:
            flash('Kunne ikke bekræfte låsekommandoen. ')
    except requests.RequestException:
        flash('Kunne ikke bekræfte låsekommandoen. ')
    return redirect('/')

@app.post('/acknowledge/<identifier>')
def acknowledge(identifier):
    try:
        flash(call_api('POST', '/acknowledge/' + identifier)['status'])
    except requests.RequestException:
        flash('Alarmen kunne ikke accepteres.')
    return redirect('/')

if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5002, threaded=True, debug=False)