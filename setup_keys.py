"""Kør én gang. Gemmer tilfældige adgangsnøgler uden at vise dem i terminalen."""
import os
import secrets
from pathlib import Path

if __name__ == '__main__':
    path = Path(__file__).with_name('secrets.env')
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as file:
        for name in ('PULSE_TOKEN', 'FALL_TOKEN', 'OPERATOR_TOKEN', 'DASHBOARD_SECRET', 'DASHBOARD_PASSWORD'):
            file.write(f'{name}={secrets.token_hex(24)}\n')
    print('secrets.env er oprettet. Filen må ikke deles eller lægges på Git.')
