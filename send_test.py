"""Erstat ESP32 med et enkelt requests-kald under test."""
import os
import sys
from uuid import uuid4
import requests

if __name__ == '__main__':
    # Eksempler: python send_test.py 74 / python send_test.py invalid / python send_test.py fall
    value = sys.argv[1]
    device = 'FALL-01' if value == 'fall' else 'PULSE-01'
    token = os.environ['FALL_TOKEN' if value == 'fall' else 'PULSE_TOKEN']
    data = {'id': str(uuid4()), 'device': device, 'bpm': None if value in ('fall', 'invalid') else int(value)}
    response = requests.post('http://127.0.0.1:5000/measurement', json=data,
                             headers={'Authorization': 'Bearer ' + token}, timeout=5)
    response.raise_for_status()
    print(response.json())
