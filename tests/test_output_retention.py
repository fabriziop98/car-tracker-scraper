"""wdxtkg4qga: output/ no tenia retencion y llego a 11,54 GB / 16.817 archivos
en produccion, acumulados desde el 2026-10-06 sin que nada avisara. La poda
tiene que ser exacta en el borde (un archivo de la corrida en curso NO se
puede borrar) y no puede abortar la corrida si falla."""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import run_batch
from run_batch import OUTPUT_RETENTION_DAYS, _prune_output_dir

NOW = datetime(2026, 11, 18, 14, 0, 0)


def archivo(directorio: Path, nombre: str, dias_de_antiguedad: float) -> Path:
    path = directorio / nombre
    path.write_text("{}\n")
    mtime = (NOW - timedelta(days=dias_de_antiguedad)).timestamp()
    os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def output_dir(tmp_path, monkeypatch) -> Path:
    directorio = tmp_path / "output"
    directorio.mkdir()
    monkeypatch.setattr(run_batch, "OUTPUT_DIR", directorio)
    return directorio


def test_borra_los_viejos_y_conserva_los_nuevos(output_dir, capsys):
    viejo = archivo(output_dir, "discovery_mercadolibre_20261001T160001.jsonl", 20)
    nuevo = archivo(output_dir, "discovery_mercadolibre_20261118T140001.jsonl", 0)

    _prune_output_dir(NOW)

    assert not viejo.exists()
    assert nuevo.exists()
    # El resumen se imprime porque es la unica senal de que la poda corrio:
    # el incidente fue justamente que nadie estaba mirando este directorio.
    assert "1 archivos de mas de 3 dias borrados" in capsys.readouterr().out


def test_el_borde_se_conserva(output_dir):
    """Exactamente OUTPUT_RETENTION_DAYS se conserva; un segundo mas, no.

    Importa cual de los dos lados del borde se queda: la corrida EN CURSO
    escribe su .jsonl y lo vuelve a leer dentro de la misma corrida, asi que
    equivocarse para el lado de borrar demasiado le saca el archivo a un
    batch vivo.
    """
    justo = archivo(output_dir, "detail_v6_borde.jsonl", OUTPUT_RETENTION_DAYS)
    pasado = archivo(
        output_dir,
        "detail_v6_pasado.jsonl",
        OUTPUT_RETENTION_DAYS + 1 / 86400,
    )

    _prune_output_dir(NOW)

    assert justo.exists()
    assert not pasado.exists()


def test_no_toca_subdirectorios(output_dir):
    sub = output_dir / "fixtures_viejos"
    sub.mkdir()
    mtime = (NOW - timedelta(days=99)).timestamp()
    os.utime(sub, (mtime, mtime))

    _prune_output_dir(NOW)

    assert sub.is_dir()


def test_sin_output_dir_no_explota(tmp_path, monkeypatch):
    monkeypatch.setattr(run_batch, "OUTPUT_DIR", tmp_path / "no_existe")

    _prune_output_dir(NOW)  # no debe levantar


def test_un_archivo_que_no_se_puede_borrar_no_aborta_el_resto(
    output_dir, monkeypatch, capsys
):
    """Best-effort: no scrapear porque no se pudo borrar un .jsonl seria peor."""
    trabado = archivo(output_dir, "detail_trabado.jsonl", 10)
    borrable = archivo(output_dir, "detail_borrable.jsonl", 10)

    unlink_real = Path.unlink

    def unlink_que_falla(self, *args, **kwargs):
        if self.name == "detail_trabado.jsonl":
            raise PermissionError(13, "Permission denied")
        return unlink_real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink_que_falla)

    _prune_output_dir(NOW)

    assert trabado.exists()
    assert not borrable.exists()
    salida = capsys.readouterr().out
    assert "no pude borrar detail_trabado.jsonl" in salida
    assert "1 archivos de mas de 3 dias borrados" in salida
