import time
from machine import ADC, Pin

# --- Indstillinger ---
PULSE_PIN = 34        # ADC1-pin (ADC2 virker ikke, når Wi-Fi er tændt)
GRAENSE = 2500        # ADC-værdi: over denne = hjerteslag
HYSTERESE = 50        # skal under GRAENSE - HYSTERESE, før næste slag kan tælles
MIN_MS = 400          # slag tættere end 400 ms ignoreres (maks. 150 BPM)
MAX_MS = 2000         # længere pause tælles ikke som interval (min. 30 BPM)
SAMPLE_MS = 20        # ca. 50 målinger pr. sekund
MAALETID_MS = 10000   # hver måling varer 10 sekunder
SEND_TO_API = True   # start med at teste sensoren uden Wi-Fi

adc = ADC(Pin(PULSE_PIN))
adc.atten(ADC.ATTN_11DB)

if SEND_TO_API:
    import network
    import os
    import requests
    from ubinascii import hexlify

    from secrets import WIFI_SSID, WIFI_PASSWORD, PI_IP, PULSE_TOKEN

    wifi = network.WLAN(network.STA_IF)
    wifi.active(True)
    wifi.connect(WIFI_SSID, WIFI_PASSWORD)

    deadline = time.ticks_add(time.ticks_ms(), 15000)
    while not wifi.isconnected():
        if time.ticks_diff(deadline, time.ticks_ms()) <= 0:
            raise RuntimeError("Kunne ikke forbinde til Wi-Fi")
        time.sleep_ms(250)

    print("ESP32 på Wi-Fi:", wifi.ifconfig()[0])


def laes_signal():
    # Gennemsnit af 16 målinger, skaleret til 12 bit (0-4095).
    return sum(adc.read_u16() >> 4 for _ in range(16)) // 16


def median(vaerdier):
    # Medianen dæmper effekten af enkelte for korte eller lange intervaller.
    return sorted(vaerdier)[len(vaerdier) // 2]


def measure_pulse():
    beat = False
    sidste = None          # tidspunkt for sidste godkendte slag
    intervaller = []
    raw_min = 4095
    raw_max = 0
    start = time.ticks_ms()

    while time.ticks_diff(time.ticks_ms(), start) < MAALETID_MS:
        vaerdi = laes_signal()
        nu = time.ticks_ms()
        raw_min = min(raw_min, vaerdi)
        raw_max = max(raw_max, vaerdi)

        if not beat and vaerdi > GRAENSE:
            beat = True
            if sidste is None:
                sidste = nu        # første slag: intet interval at måle endnu
            else:
                forskel = time.ticks_diff(nu, sidste)
                if forskel >= MIN_MS:
                    sidste = nu
                    if forskel <= MAX_MS:     # ikke første slag efter en pause
                        intervaller = (intervaller + [forskel])[-5:]
                        if len(intervaller) >= 3:
                            print("  BPM nu:", 60000 // median(intervaller))
        elif beat and vaerdi < GRAENSE - HYSTERESE:
            beat = False

        time.sleep_ms(SAMPLE_MS)

    # Brug min/maks til at justere GRAENSE: den skal ligge mellem de to.
    print("Råsignal min/maks:", raw_min, raw_max)
    print("Intervaller mellem slag (ms):", intervaller)

    if len(intervaller) < 3:
        return None
    if time.ticks_diff(time.ticks_ms(), sidste) > MAX_MS:
        return None            # ingen slag til sidst, fingeren er nok fjernet
    return 60000 // median(intervaller)


def send_measurement(bpm):
    # Lav et nyt UUID (version 4) til hver måling.
    random_bytes = bytearray(os.urandom(16))
    random_bytes[6] = (random_bytes[6] & 15) | 64
    random_bytes[8] = (random_bytes[8] & 63) | 128
    value = hexlify(random_bytes).decode()
    event_id = "-".join(
        (value[:8], value[8:12], value[12:16], value[16:20], value[20:])
    )

    response = requests.post(
        "http://{}:5000/measurement".format(PI_IP),
        headers={
            "Authorization": "Bearer " + PULSE_TOKEN,
            "Content-Type": "application/json",
        },
        json={"id": event_id, "device": "PULSE-01", "bpm": bpm},
        timeout=5,
    )
    try:
        print("API-svar:", response.status_code, response.text)
    finally:
        response.close()


while True:
    print("Måler i 10 sekunder. Hold fingeren roligt.")
    bpm = measure_pulse()
    print("Puls:", bpm if bpm is not None else "Intet stabilt signal")

    if SEND_TO_API and bpm is not None:
        try:
            send_measurement(bpm)
        except OSError as error:
            print("Kunne ikke sende målingen:", error)

    time.sleep_ms(1000)