"""wdxtkg4jnf: el registro de fuentes se parte entre dos procesos (la notebook
corre kavak/deruedas desde IP residencial, el VPS el resto), asi que la
seleccion por entorno tiene que ser exacta y ruidosa."""
from __future__ import annotations

import pytest

from run_batch import SOURCES, active_sources

ALL_SLUGS = {s.slug for s in SOURCES}


def slugs(selected) -> set[str]:
    return {s.slug for s in selected}


def test_sin_variables_corren_todas(monkeypatch):
    monkeypatch.delenv("SCRAPER_ONLY_SOURCES", raising=False)
    monkeypatch.delenv("SCRAPER_SKIP_SOURCES", raising=False)
    assert slugs(active_sources()) == ALL_SLUGS


def test_only_deja_solo_esas(monkeypatch):
    monkeypatch.setenv("SCRAPER_ONLY_SOURCES", "kavak,deruedas")
    monkeypatch.delenv("SCRAPER_SKIP_SOURCES", raising=False)
    assert slugs(active_sources()) == {"kavak", "deruedas"}


def test_skip_deja_el_resto(monkeypatch):
    monkeypatch.delenv("SCRAPER_ONLY_SOURCES", raising=False)
    monkeypatch.setenv("SCRAPER_SKIP_SOURCES", "kavak,deruedas")
    assert slugs(active_sources()) == ALL_SLUGS - {"kavak", "deruedas"}


def test_los_dos_lados_juntos_cubren_todo_sin_solaparse(monkeypatch):
    """La propiedad que importa: ninguna fuente corre dos veces ni queda huerfana."""
    monkeypatch.setenv("SCRAPER_ONLY_SOURCES", "kavak,deruedas")
    monkeypatch.delenv("SCRAPER_SKIP_SOURCES", raising=False)
    notebook = slugs(active_sources())

    monkeypatch.delenv("SCRAPER_ONLY_SOURCES", raising=False)
    monkeypatch.setenv("SCRAPER_SKIP_SOURCES", "kavak,deruedas")
    vps = slugs(active_sources())

    assert notebook & vps == set()
    assert notebook | vps == ALL_SLUGS


def test_tolera_espacios(monkeypatch):
    monkeypatch.setenv("SCRAPER_ONLY_SOURCES", " kavak , deruedas ")
    monkeypatch.delenv("SCRAPER_SKIP_SOURCES", raising=False)
    assert slugs(active_sources()) == {"kavak", "deruedas"}


@pytest.mark.parametrize("var", ["SCRAPER_ONLY_SOURCES", "SCRAPER_SKIP_SOURCES"])
def test_un_slug_desconocido_falla_en_vez_de_ignorarse(monkeypatch, var):
    # Un typo que silenciosamente no corra nada (o que haga correr una fuente
    # en los dos lados a la vez) es el modo de falla caro: sin error, sin log,
    # y el sintoma aparece dias despues como dato faltante.
    monkeypatch.delenv("SCRAPER_ONLY_SOURCES", raising=False)
    monkeypatch.delenv("SCRAPER_SKIP_SOURCES", raising=False)
    monkeypatch.setenv(var, "kavakk")

    with pytest.raises(SystemExit) as exc:
        active_sources()

    assert "kavakk" in str(exc.value)


def test_una_combinacion_que_no_deja_nada_falla(monkeypatch):
    monkeypatch.setenv("SCRAPER_ONLY_SOURCES", "kavak")
    monkeypatch.setenv("SCRAPER_SKIP_SOURCES", "kavak")

    with pytest.raises(SystemExit):
        active_sources()
