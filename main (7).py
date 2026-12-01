
from machine import Pin, DAC, I2C, WDT
import machine
import network
import esp32
import time
import math
import struct
import secrets
import requests
import hashlib
import json
from ubinascii import hexlify


# =====================================
# 1. KONFIGURATION
# =====================================

ALARM_GPIO = 32
ANNULLERING_GPIO = 19
LYD_GPIO = 25

SDA_GPIO = 21
SCL_GPIO = 22

MPU_ADRESSE = 0x68

TIDSGRAENSE = 3000
DEBOUNCE = 50

# Lyd
SAMPLE_INTERVAL = 125
LYDBLOK = 128
GENTAGELSES_INTERVAL = 15000

# Faldregistrering
FRIT_FALD = 0.7
SAMMENSTOED = 1.8
FALD_TIDSGRAENSE = 1500

# Wi-Fi
WIFI_KONTROL_INTERVAL = 1000
WIFI_GENFORSOEG = 30000

# MPU6050
MPU_GENFORSOEG = 5000

# Watchdog
WATCHDOG_TIMEOUT = 10000

# API
API_URL = "http://{}:5000/measurement".format(secrets.PI_IP)
DEVICE_ID = "FALL-01"
API_GENFORSOEG = 3000
NVS_BUFFER = 8192


# =====================================
# 2. GLOBALE VARIABLER
# =====================================

alarm_aktiv = False
alarm_id = None
alarm_nummer = 0

fald_start = None
naeste_gentagelse = None

api_koe = []
sidste_api_forsoeg = None

dac = None
lydfil = None
lyd_deadline = 0
aktuel_besked = None

i2c = None
mpu_klar = False
sidste_mpu_forsoeg = None

wifi = None
wifi_forbundet = False
sidste_wifi_kontrol = None
sidste_wifi_forsoeg = None

nvs = None
wdt = None


# =====================================
# 3. PERMANENT ALARMLAGRING - NVS
# =====================================

def lav_alarm_id(nummer):
    # Samme enhed og alarmnummer giver samme UUID ved genstart.
    data = machine.unique_id() + str(nummer).encode()
    return hexlify(hashlib.sha256(data).digest()[:16]).decode()


def gem_alarmtilstand():
    if nvs is None:
        raise RuntimeError("NVS ikke klar")
    data = json.dumps([alarm_nummer, alarm_aktiv, api_koe]).encode()
    if len(data) > NVS_BUFFER:
        raise RuntimeError("API-koe fuld; ingen beskeder slettet")
    nvs.set_blob("api_state_v1", data)
    nvs.commit()
    print("Alarmtilstand gemt")


def hent_alarmtilstand():
    global nvs, alarm_aktiv, alarm_id, alarm_nummer, api_koe
    nvs = esp32.NVS("faldalarm")
    buffer = bytearray(NVS_BUFFER)
    try:
        antal = nvs.get_blob("api_state_v1", buffer)
    except OSError as e:
        if not e.args or e.args[0] not in (-4354, 4354):
            raise
        # Migrer den oprindelige alarmtaeller uden at slette den.
        try:
            vaerdi = nvs.get_i32("alarm")
        except OSError as e:
            if not e.args or e.args[0] not in (-4354, 4354):
                raise
            vaerdi = 0
        alarm_nummer = abs(vaerdi)
        alarm_aktiv = vaerdi > 0
        if alarm_aktiv:
            api_koe.append(lav_alarm_id(alarm_nummer))
        gem_alarmtilstand()
    else:
        alarm_nummer, alarm_aktiv, api_koe = json.loads(bytes(buffer[:antal]).decode())
    if alarm_aktiv:
        alarm_id = lav_alarm_id(alarm_nummer)
        print("Aktiv alarm fundet i flash")
    else:
        print("Ingen aktiv alarm i flash")
    print("Ventende API-beskeder:", len(api_koe))


# =====================================
# 4. WI-FI
# =====================================

def init_wifi():

    global wifi

    try:

        wifi = network.WLAN(network.STA_IF)
        wifi.active(True)

        print("Wi-Fi-interface klar")

    except OSError as e:

        wifi = None

        print("Wi-Fi initialiseringsfejl:", e)


def opdater_wifi():

    global wifi_forbundet
    global sidste_wifi_kontrol
    global sidste_wifi_forsoeg

    nu = time.ticks_ms()

    if sidste_wifi_kontrol is not None:

        if time.ticks_diff(
            nu, sidste_wifi_kontrol
        ) < WIFI_KONTROL_INTERVAL:

            return

    sidste_wifi_kontrol = nu

    try:

        if wifi is not None:

            if wifi.isconnected():

                if not wifi_forbundet:

                    wifi_forbundet = True

                    print("Wi-Fi forbundet!")
                    print("IP-adresse:", wifi.ifconfig()[0])

                return

        if wifi_forbundet:

            wifi_forbundet = False
            sidste_wifi_forsoeg = None

            print("Wi-Fi-forbindelse mistet")

        if sidste_wifi_forsoeg is not None:

            if time.ticks_diff(
                nu, sidste_wifi_forsoeg
            ) < WIFI_GENFORSOEG:

                return

        sidste_wifi_forsoeg = nu

        if wifi is None:
            init_wifi()

        if wifi is None:
            return

        print("Forbinder til Wi-Fi...")

        try:
            wifi.disconnect()
        except OSError:
            pass

        wifi.connect(
            secrets.WIFI_SSID,
            secrets.WIFI_PASSWORD
        )

    except OSError as e:

        print("Wi-Fi fejl:", e)


# =====================================
# 5. DAC OG PAM8403
# =====================================

def init_dac():

    global dac

    dac = DAC(Pin(LYD_GPIO))
    dac.write(128)

    print("DAC klar")


def stop_tale():

    global lydfil
    global aktuel_besked

    if lydfil is not None:

        lydfil.close()
        lydfil = None

    aktuel_besked = None

    dac.write(128)


def start_tale(filnavn):

    global lydfil
    global lyd_deadline
    global aktuel_besked

    stop_tale()

    try:

        lydfil = open(filnavn, "rb")
        aktuel_besked = filnavn

        print("Afspiller:", filnavn)

        lyd_deadline = time.ticks_us()

    except OSError as e:

        print("Lydfil kunne ikke aabnes:", e)


def afspil_lydblok():

    global lyd_deadline
    global naeste_gentagelse

    if lydfil is None:
        return

    data = lydfil.read(LYDBLOK)

    if not data:

        afsluttet_besked = aktuel_besked

        stop_tale()

        print("Afspilning afsluttet")

        if alarm_aktiv and afsluttet_besked == "alarm.raw":

            naeste_gentagelse = time.ticks_add(
                time.ticks_ms(),
                GENTAGELSES_INTERVAL
            )

        return

    if time.ticks_diff(
        time.ticks_us(), lyd_deadline
    ) > 2000:

        lyd_deadline = time.ticks_us()

    for sample in data:

        while time.ticks_diff(
            lyd_deadline, time.ticks_us()
        ) > 0:

            pass

        dac.write(sample)

        lyd_deadline = time.ticks_add(
            lyd_deadline,
            SAMPLE_INTERVAL
        )


# =====================================
# 6. GENTAGELSE AF HJAELPEBESKED
# =====================================

def gentag_hjaelpebesked():

    global naeste_gentagelse

    if not alarm_aktiv:
        return

    if naeste_gentagelse is None:
        return

    if lydfil is not None:
        return

    nu = time.ticks_ms()

    if time.ticks_diff(
        nu, naeste_gentagelse
    ) >= 0:

        start_tale("hjaelp.raw")

        naeste_gentagelse = time.ticks_add(
            nu,
            GENTAGELSES_INTERVAL
        )


# =====================================
# 7. MPU6050
# =====================================

def init_mpu():

    global i2c
    global mpu_klar
    global sidste_mpu_forsoeg
    global fald_start

    sidste_mpu_forsoeg = time.ticks_ms()

    mpu_klar = False
    fald_start = None

    try:

        i2c = I2C(
            0,
            sda=Pin(SDA_GPIO),
            scl=Pin(SCL_GPIO),
            freq=400000
        )

        # Vaek MPU6050
        i2c.writeto_mem(
            MPU_ADRESSE, 0x6B, b"\x00"
        )

        # Accelerometer +/- 8g
        i2c.writeto_mem(
            MPU_ADRESSE, 0x1C, b"\x10"
        )

        # Digitalt lavpasfilter
        i2c.writeto_mem(
            MPU_ADRESSE, 0x1A, b"\x03"
        )

        # Sample rate 100 Hz
        i2c.writeto_mem(
            MPU_ADRESSE, 0x19, b"\x09"
        )

        time.sleep_ms(100)

        mpu_klar = True

        print("MPU6050 klar")

    except OSError as e:

        print("MPU6050 fejl:", e)
        print("Manuel alarm er stadig aktiv")


def opdater_mpu():

    if mpu_klar:
        return

    nu = time.ticks_ms()

    if sidste_mpu_forsoeg is not None:

        if time.ticks_diff(
            nu, sidste_mpu_forsoeg
        ) < MPU_GENFORSOEG:

            return

    print("Genforbinder til MPU6050...")

    init_mpu()


def laes_acceleration():

    data = i2c.readfrom_mem(
        MPU_ADRESSE, 0x3B, 6
    )

    x, y, z = struct.unpack(">hhh", data)

    ax = x / 4096
    ay = y / 4096
    az = z / 4096

    return math.sqrt(
        ax * ax +
        ay * ay +
        az * az
    )


# =====================================
# 8. TRYKKNAPPER
# =====================================

class Trykknap:

    def __init__(self, gpio):

        self.gpio = gpio

        self.pin = Pin(
            gpio,
            Pin.IN,
            Pin.PULL_UP
        )

        self.antal = 0
        self.starttid = 0
        self.stabil = self.pin.value()
        self.sidste = self.stabil
        self.aendring = time.ticks_ms()

    def registrer(self):

        nu = time.ticks_ms()
        status = self.pin.value()

        if self.antal > 0:

            if time.ticks_diff(
                nu, self.starttid
            ) > TIDSGRAENSE:

                self.antal = 0

        if status != self.sidste:

            self.aendring = nu
            self.sidste = status

        if time.ticks_diff(
            nu, self.aendring
        ) >= DEBOUNCE:

            if status != self.stabil:

                self.stabil = status

                if status == 0:

                    if self.antal == 0:
                        self.starttid = nu

                    self.antal += 1

                    print(
                        "GPIO", self.gpio,
                        "Tryk:", self.antal
                    )

                    if self.antal == 3:

                        self.antal = 0
                        return True

        return False


alarmknap = Trykknap(ALARM_GPIO)
blaa_knap = Trykknap(ANNULLERING_GPIO)


# =====================================
# 9. API - FORBEREDT TIL SERVER
# =====================================

def send_api(haendelse, aarsag):
    # Fase 1: kun aktivering understottes af det originale API.
    if haendelse == "alarm":
        if alarm_id not in api_koe:
            api_koe.append(alarm_id)
        gem_alarmtilstand()
    else:
        print("Annullering kun lokal i fase 1")


def send_alarm():
    global sidste_api_forsoeg
    if not wifi_forbundet or not api_koe:
        return
    nu = time.ticks_ms()
    if sidste_api_forsoeg is not None and time.ticks_diff(nu, sidste_api_forsoeg) < API_GENFORSOEG:
        return
    sidste_api_forsoeg = nu
    data = {"id": api_koe[0], "device": DEVICE_ID, "bpm": None}
    svar = None
    try:
        print("API sender:", data)
        svar = requests.post(API_URL, json=data,
                             headers={"Authorization": "Bearer " + secrets.FALL_TOKEN,
                                      "Content-Type": "application/json"}, timeout=2)
        print("API status:", svar.status_code)
        print("API svar:", svar.text)
        if svar.status_code in (200, 201):
            ident = api_koe.pop(0)
            try:
                gem_alarmtilstand()
            except Exception:
                api_koe.insert(0, ident)
                raise
    except OSError as e:
        print("API/NVS fejl:", e)
    finally:
        if svar is not None:
            svar.close()


# =====================================
# 10. AKTIVER ALARM
# =====================================

def aktiver_alarm(aarsag):

    global alarm_aktiv
    global alarm_id
    global alarm_nummer
    global fald_start
    global naeste_gentagelse

    if alarm_aktiv:
        return

    alarm_aktiv = True
    alarm_nummer += 1

    alarm_id = lav_alarm_id(alarm_nummer)

    fald_start = None
    naeste_gentagelse = None

    blaa_knap.antal = 0

    print("ALARM AKTIVERET")
    print("Aarsag:", aarsag)

    send_api("alarm", aarsag)

    start_tale("alarm.raw")

    if lydfil is None:

        naeste_gentagelse = time.ticks_add(
            time.ticks_ms(),
            GENTAGELSES_INTERVAL
        )


# =====================================
# 11. ANNULLER ALARM
# =====================================

def annuller_alarm():

    global alarm_aktiv
    global fald_start
    global naeste_gentagelse

    if not alarm_aktiv:
        return

    alarm_aktiv = False

    fald_start = None
    naeste_gentagelse = None

    alarmknap.antal = 0
    blaa_knap.antal = 0

    print("ALARM ANNULLERET")

    gem_alarmtilstand()

    send_api(
        "cancel",
        "annulleringsknap"
    )

    start_tale("annullering.raw")


# =====================================
# 12. GENETABLER AKTIV ALARM
# =====================================

def genetabler_alarm():

    global naeste_gentagelse

    if not alarm_aktiv:
        return

    print("Genetablerer aktiv alarm")

    start_tale("alarm.raw")

    if lydfil is None:

        naeste_gentagelse = time.ticks_add(
            time.ticks_ms(),
            GENTAGELSES_INTERVAL
        )


# =====================================
# 13. FALDREGISTRERING
# =====================================

def registrer_fald():

    global fald_start

    if alarm_aktiv:
        return

    acceleration = laes_acceleration()
    nu = time.ticks_ms()

    if fald_start is None:

        if acceleration < FRIT_FALD:

            fald_start = nu

            print(
                "Muligt frit fald:",
                acceleration, "g"
            )

    else:

        forloebet_tid = time.ticks_diff(
            nu, fald_start
        )

        if forloebet_tid > FALD_TIDSGRAENSE:

            fald_start = None

        elif acceleration > SAMMENSTOED:

            print(
                "Sammenstoed:",
                acceleration, "g"
            )

            fald_start = None

            aktiver_alarm("fald")


# =====================================
# 14. OPSTART
# =====================================

def opstart():

    global wdt, alarm_aktiv, alarm_id

    print("")
    print("==========================")
    print("FALDALARM STARTER")
    print("==========================")

    reset_aarsag = machine.reset_cause()
    print("Reset-aarsag:", reset_aarsag)

    # Start watchdog
    wdt = WDT(timeout=WATCHDOG_TIMEOUT)

    print("Watchdog aktiv: 10 sekunder")

    # Initialiser hardware
    init_dac()
    wdt.feed()

    hent_alarmtilstand()
    if reset_aarsag == machine.SOFT_RESET and alarm_aktiv:
        # Udviklingsgenstart: nulstil kun lokal alarm, bevar API-koe.
        alarm_aktiv = False
        alarm_id = None
        gem_alarmtilstand()
        print("Soft reboot: lokal alarm nulstillet")
    wdt.feed()

    init_mpu()
    wdt.feed()

    init_wifi()
    wdt.feed()

    print("")
    print("FALDALARM KLAR")
    print("GPIO25: PAM8403")
    print("GPIO32: Manuel alarm")
    print("GPIO19: Annullering")
    print("GPIO21: MPU6050 SDA")
    print("GPIO22: MPU6050 SCL")
    print("Gentagelsesinterval: 15 sekunder")

    genetabler_alarm()


# =====================================
# 15. HOVEDPROGRAM
# =====================================

def hovedprogram():

    global mpu_klar
    global fald_start
    global sidste_mpu_forsoeg

    opstart()

    sidste_maaling = time.ticks_ms()

    while True:

        # Manuel alarm
        if alarmknap.registrer():

            aktiver_alarm("manuel")

        # Annullering
        if blaa_knap.registrer():

            annuller_alarm()

        # Faldregistrering
        if (
            mpu_klar
            and lydfil is None
            and not alarm_aktiv
        ):

            nu = time.ticks_ms()

            if time.ticks_diff(
                nu, sidste_maaling
            ) >= 10:

                sidste_maaling = nu

                try:

                    registrer_fald()

                except OSError as e:

                    print("MPU6050 fejl:", e)

                    mpu_klar = False
                    fald_start = None

                    sidste_mpu_forsoeg = time.ticks_ms()

        # Gentag hjaelpebesked
        gentag_hjaelpebesked()

        # Afspil lyd
        afspil_lydblok()

        # Netvaerk og sensor-genforbindelse
        # foretages kun uden aktiv tale
        if lydfil is None:

            opdater_wifi()

            opdater_mpu()

            send_alarm()

            time.sleep_ms(2)

        # Nulstil watchdog efter gennemfoert loop
        wdt.feed()


# =====================================
# 16. AUTOMATISK FEJLHAANDTERING
# =====================================

try:

    hovedprogram()

except KeyboardInterrupt:

    print("Program stoppet manuelt")

    if dac is not None:
        stop_tale()

    print("Watchdog kan stadig genstarte ESP32")

except Exception as e:

    print("")
    print("KRITISK PROGRAMFEJL:")
    print(e)

    print("ESP32 genstarter om 3 sekunder")

    time.sleep(3)

    machine.reset()