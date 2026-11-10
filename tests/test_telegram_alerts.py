"""wdxtkg4jfj: el prefijo de entorno es lo unico que distingue una alerta del
circuit breaker de produccion de una del stack local - comparten bot y canal."""
from __future__ import annotations

import pytest

from car_tracker_scraper.antiblocking.telegram_alerts import _env_label, send_telegram_alert


@pytest.mark.parametrize(
    ("env_value", "expected"),
    [
        ("LOCAL", "LOCAL"),
        ("prod", "PROD"),
        ("  prod  ", "PROD"),
    ],
)
def test_env_label_normaliza_a_mayusculas(monkeypatch, env_value, expected):
    monkeypatch.setenv("CAR_TRACKER_ENV", env_value)
    assert _env_label() == expected


@pytest.mark.parametrize("env_value", ["", "   "])
def test_env_label_vacio_grita_en_vez_de_asumir_local(monkeypatch, env_value):
    # Asumir LOCAL haria que una alerta real del VPS se lea como de desarrollo
    # y se ignore; la etiqueta ruidosa es el comportamiento deseado.
    monkeypatch.setenv("CAR_TRACKER_ENV", env_value)
    assert _env_label() == "ENTORNO-DESCONOCIDO"


def test_env_label_sin_variable_definida(monkeypatch):
    monkeypatch.delenv("CAR_TRACKER_ENV", raising=False)
    assert _env_label() == "ENTORNO-DESCONOCIDO"


def test_alerta_sale_prefijada_con_el_entorno(monkeypatch):
    monkeypatch.setenv("CAR_TRACKER_ENV", "prod")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100999")
    enviado = {}

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def _fake_urlopen(request, timeout=None):
        enviado["data"] = request.data.decode("utf-8")
        return _Resp()

    monkeypatch.setattr(
        "car_tracker_scraper.antiblocking.telegram_alerts.urllib.request.urlopen", _fake_urlopen
    )

    assert send_telegram_alert("mercadolibre pausada") is True
    assert "text=%5BPROD%5D+mercadolibre+pausada" in enviado["data"]


def test_sin_credenciales_no_hace_request(monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    assert send_telegram_alert("algo") is False
