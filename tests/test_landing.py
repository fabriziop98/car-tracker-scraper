"""Tests del landing zone (wdxtkg30nm). Usan moto (S3 simulado en memoria)
en vez de un MinIO real - no hay Docker en este entorno de desarrollo."""
import gzip
import os

import boto3
import pytest
from moto import mock_aws
from scrapy import Request as ScrapyRequest
from scrapy.http import HtmlResponse, Request

from car_tracker_scraper.landing.middleware import LandingZoneMiddleware
from car_tracker_scraper.landing.promotion import (
    DEFAULT_MAX_PROMOTIONS_PER_RUN,
    LandingPromotionMiddleware,
)
from car_tracker_scraper.landing.storage import (
    DEFAULT_SAMPLE_PCT,
    TIER_EPHEMERAL,
    TIER_KEEP,
    TIERS,
    LandingZoneStorage,
    sample_pct_from_env,
    storage_from_env,
    tier_for_url,
)
from car_tracker_scraper.version import PARSER_VERSION


@pytest.fixture
def moto_s3():
    with mock_aws():
        yield boto3.client("s3", region_name="us-east-1")


def _storage() -> LandingZoneStorage:
    # moto solo intercepta el endpoint "real" de AWS que boto3 arma solo -
    # con un endpoint_url custom (MinIO) no lo reconoce e intenta conectar
    # de verdad. En produccion si se pasa (apunta a MinIO); en tests, None.
    return LandingZoneStorage(
        endpoint_url=None,
        access_key="test",
        secret_key="test",
        bucket="car-tracker-raw",
    )


def test_upload_raw_creates_bucket_if_missing(moto_s3):
    storage = _storage()
    key = storage.upload_raw(source="mercadolibre", content=b"<html>hola</html>", extension="html")

    # Desde wdxtkg4ucj el nivel de retencion va adelante de la fuente.
    assert key.startswith("ephemeral/mercadolibre/")
    assert key.endswith(".html.gz")


def test_upload_raw_gzips_content(moto_s3):
    storage = _storage()
    original = b"<html>contenido de prueba</html>"
    key = storage.upload_raw(source="mercadolibre", content=original, extension="html")

    obj = storage.client.get_object(Bucket="car-tracker-raw", Key=key)
    stored_bytes = obj["Body"].read()

    assert gzip.decompress(stored_bytes) == original


def test_upload_raw_partitions_by_tier_source_and_date(moto_s3):
    storage = _storage()
    key = storage.upload_raw(source="mercadolibre", content=b"x", extension="html")
    parts = key.split("/")
    assert parts[0] in TIERS
    assert parts[1] == "mercadolibre"
    assert len(parts[2]) == 10  # YYYY-MM-DD


class _FakeSpider:
    name = "mercadolibre_discovery"


def test_middleware_uploads_response_and_sets_meta(moto_s3, monkeypatch):
    # sin LANDING_S3_ENDPOINT_URL -> boto3 arma el endpoint AWS "real" que
    # moto si sabe interceptar (ver nota en _storage() de mas arriba).
    monkeypatch.delenv("LANDING_S3_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("LANDING_S3_ACCESS_KEY", "test")
    monkeypatch.setenv("LANDING_S3_SECRET_KEY", "test")
    monkeypatch.setenv("LANDING_S3_BUCKET", "car-tracker-raw")

    mw = LandingZoneMiddleware()
    request = Request("https://autos.mercadolibre.com.ar/fiat")
    response = HtmlResponse(url=request.url, body=b"<html>listado</html>", request=request)
    spider = _FakeSpider()

    result = mw.process_response(request, response, spider)

    assert result is response
    assert request.meta["s3_key"].split("/")[0] in TIERS
    assert request.meta["s3_key"].split("/")[1] == "mercadolibre"
    assert request.meta["http_status"] == 200
    assert request.meta["parser_version"] == PARSER_VERSION


# ---------------------------------------------------------------------------
# wdxtkg4ucj: muestreo deterministico + dos niveles de retencion + promocion
# ---------------------------------------------------------------------------

#: URLs con la forma real de las de produccion: mismo host y mismo patron,
#: variando solo el id. Es a proposito el caso DIFICIL para un hash - entradas
#: casi identicas, agrupadas - que es donde un muestreo mal elegido se
#: desbalancea. Un corpus de URLs sin relacion entre si seria mas facil de
#: pasar y menos parecido a lo que pasa en la realidad.
def _corpus_realista(n: int) -> list[str]:
    return [
        f"https://auto.mercadolibre.com.ar/MLA-{1000000000 + i}-volkswagen-amarok-_JM"
        for i in range(n)
    ]


def test_tier_es_deterministico_para_la_misma_url():
    url = "https://auto.mercadolibre.com.ar/MLA-1234567890-fiat-cronos-_JM"
    # Mil veces el mismo resultado, y lo que importa de verdad: tiene que
    # sobrevivir a un proceso nuevo. zlib.crc32 si; hash() de str esta
    # salteado por PYTHONHASHSEED y daria un lado distinto por corrida.
    assert len({tier_for_url(url, 1) for _ in range(1000)}) == 1


def test_tier_sobrevive_a_un_proceso_nuevo():
    import subprocess
    import sys

    url = "https://auto.mercadolibre.com.ar/MLA-1234567890-fiat-cronos-_JM"
    esperado = tier_for_url(url, 1)
    prog = (
        "from car_tracker_scraper.landing.storage import tier_for_url;"
        f"print(tier_for_url({url!r}, 1))"
    )
    # PYTHONHASHSEED distinto a proposito: con hash() este test falla.
    salidas = set()
    for seed in ("0", "1", "12345"):
        out = subprocess.run(
            [sys.executable, "-c", prog],
            capture_output=True,
            text=True,
            env={"PYTHONHASHSEED": seed, "PATH": os.environ.get("PATH", "")},
            check=True,
        )
        salidas.add(out.stdout.strip())
    assert salidas == {esperado}


def test_proporcion_del_muestreo_cae_donde_se_espera():
    corpus = _corpus_realista(10000)
    en_keep = sum(1 for u in corpus if tier_for_url(u, 1) == TIER_KEEP)
    # 1% de 10.000 son 100. La banda es holgada porque esto afirma "el
    # muestreo no esta roto ni desbalanceado", no un valor exacto: fijarlo
    # clavado lo volveria un test que se rompe al cambiar una URL del corpus.
    assert 60 <= en_keep <= 160, en_keep


def test_proporcion_escala_con_el_porcentaje():
    corpus = _corpus_realista(10000)
    en_keep_10 = sum(1 for u in corpus if tier_for_url(u, 10) == TIER_KEEP)
    assert 850 <= en_keep_10 <= 1150, en_keep_10


def test_los_extremos_no_muestrean():
    url = "https://auto.mercadolibre.com.ar/MLA-1-x-_JM"
    assert tier_for_url(url, 100) == TIER_KEEP
    assert tier_for_url(url, 0) == TIER_EPHEMERAL


def test_sample_pct_basura_cae_al_default(monkeypatch):
    # Un valor invalido no puede degradar en silencio ni al 0% (dejaria el
    # nivel de 90 dias vacio) ni al 100% (el problema de disco de este ticket).
    monkeypatch.setenv("LANDING_SAMPLE_PCT", "muchisimo")
    assert sample_pct_from_env() == DEFAULT_SAMPLE_PCT
    monkeypatch.setenv("LANDING_SAMPLE_PCT", "")
    assert sample_pct_from_env() == DEFAULT_SAMPLE_PCT
    monkeypatch.setenv("LANDING_SAMPLE_PCT", "7")
    assert sample_pct_from_env() == 7


def test_upload_raw_pone_el_nivel_adelante_del_key(moto_s3):
    storage = _storage()
    k_keep = storage.upload_raw(source="kavak", content=b"x", extension="html", tier=TIER_KEEP)
    k_eph = storage.upload_raw(source="kavak", content=b"x", extension="html", tier=TIER_EPHEMERAL)

    assert k_keep.startswith("keep/kavak/")
    assert k_eph.startswith("ephemeral/kavak/")
    # El resto del layout no cambia: {nivel}/{fuente}/{YYYY-MM-DD}/...
    assert len(k_keep.split("/")[2]) == 10


def test_upload_raw_rechaza_un_nivel_desconocido(moto_s3):
    with pytest.raises(ValueError):
        _storage().upload_raw(source="kavak", content=b"x", extension="html", tier="forever")


def test_upload_raw_por_defecto_es_ephemeral(moto_s3):
    # El olvido tiene que costar un raw perdido, no 90 dias de disco.
    key = _storage().upload_raw(source="kavak", content=b"x", extension="html")
    assert key.startswith("ephemeral/")


def test_todo_key_que_el_middleware_genera_cae_en_un_nivel_conocido(moto_s3, monkeypatch):
    """La propiedad que impide el trap de las reglas de lifecycle.

    Un prefijo que el middleware genera y que ninguna regla de ILM cubre no
    expira NUNCA, y el sintoma seria "el disco no baja aunque el cambio este
    hecho". El lado de las reglas lo afirma minio/test_lifecycle_rules.py en
    el repo car-tracker; este lado afirma que no hay un tercer prefijo.
    """
    monkeypatch.delenv("LANDING_S3_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("LANDING_S3_BUCKET", "car-tracker-raw")
    monkeypatch.setenv("LANDING_SAMPLE_PCT", "50")  # para que salgan los dos
    mw = LandingZoneMiddleware()

    niveles = set()
    for url in _corpus_realista(200):
        request = Request(url)
        response = HtmlResponse(url=url, body=b"<html>x</html>", request=request)
        mw.process_response(request, response, _FakeSpider())
        niveles.add(request.meta["s3_key"].split("/")[0])

    assert niveles  # un corpus que no genero nada se leeria igual que "todo bien"
    assert niveles <= set(TIERS)


# --- promocion (ephemeral/ -> keep/) ---------------------------------------


class _FakeDetailSpider:
    name = "autocity_detail"

    def __init__(self):
        self.logger = _FakeLogger()


class _FakeDiscoverySpider:
    name = "autocity_discovery"

    def __init__(self):
        self.logger = _FakeLogger()


class _FakeLogger:
    def __init__(self):
        self.warnings = []
        self.infos = []

    def warning(self, msg, *args):
        self.warnings.append(msg % args if args else msg)

    def info(self, msg, *args):
        self.infos.append(msg % args if args else msg)

    def debug(self, msg, *args):
        pass


def _response_con_raw(storage, url="https://www.autocity.com.ar/usados/ford-focus-1", body=b"<html/>"):
    key = storage.upload_raw(source="autocity", content=body, extension="html", tier=TIER_EPHEMERAL)
    request = Request(url)
    request.meta["s3_key"] = key
    return HtmlResponse(url=url, body=body, request=request), key


def test_promote_copia_y_no_mueve(moto_s3):
    storage = _storage()
    key = storage.upload_raw(source="kavak", content=b"<html/>", extension="html", tier=TIER_EPHEMERAL)

    target = storage.promote(key)

    assert target == key.replace("ephemeral/", "keep/", 1)
    # Las dos tienen que existir: el original se deja expirar solo por su
    # propia regla, borrarlo seria un DELETE por cada fallo contra el mismo
    # MinIO que recibe ~51.000 PUTs/dia.
    assert storage.client.get_object(Bucket=storage.bucket, Key=target)
    assert storage.client.get_object(Bucket=storage.bucket, Key=key)


def test_promote_es_idempotente_si_ya_estaba_en_keep(moto_s3):
    storage = _storage()
    key = storage.upload_raw(source="kavak", content=b"x", extension="html", tier=TIER_KEEP)
    assert storage.promote(key) == key


def test_promote_rechaza_un_key_del_layout_viejo(moto_s3):
    # Sin prefijo de nivel no hay un keep/ equivalente, y adivinarlo crearia
    # un key que ninguna regla de lifecycle cubre.
    with pytest.raises(ValueError):
        _storage().promote("mercadolibre/2026-10-01/120000_abcd1234.html.gz")


def test_detail_sin_items_promueve_el_raw(moto_s3):
    storage = _storage()
    mw = LandingPromotionMiddleware(storage=storage)
    response, key = _response_con_raw(storage)
    spider = _FakeDetailSpider()

    list(mw.process_spider_output(response, iter([]), spider))

    assert mw.promoted == 1
    assert storage.client.get_object(Bucket=storage.bucket, Key=key.replace("ephemeral/", "keep/", 1))


def test_detail_con_items_no_promueve_y_pasa_los_items(moto_s3):
    storage = _storage()
    mw = LandingPromotionMiddleware(storage=storage)
    response, key = _response_con_raw(storage)

    salida = list(mw.process_spider_output(response, iter([{"a": 1}, {"a": 2}]), _FakeDetailSpider()))

    assert salida == [{"a": 1}, {"a": 2}]
    assert mw.promoted == 0


def test_un_request_no_cuenta_como_item(moto_s3):
    # Un detail spider que sigue un link sigue sin haber extraido ESTA response.
    storage = _storage()
    mw = LandingPromotionMiddleware(storage=storage)
    response, _ = _response_con_raw(storage)

    salida = list(
        mw.process_spider_output(response, iter([ScrapyRequest("https://x.test/y")]), _FakeDetailSpider())
    )

    assert len(salida) == 1
    assert mw.promoted == 1


def test_discovery_sin_items_no_promueve(moto_s3):
    # Para Discovery "cero items" es el caso normal: emite Requests.
    storage = _storage()
    mw = LandingPromotionMiddleware(storage=storage)
    response, _ = _response_con_raw(storage)

    list(mw.process_spider_output(response, iter([]), _FakeDiscoverySpider()))

    assert mw.promoted == 0


def test_sin_s3_key_no_promueve_ni_explota(moto_s3):
    storage = _storage()
    mw = LandingPromotionMiddleware(storage=storage)
    url = "https://www.autocity.com.ar/usados/sin-landing"
    response = HtmlResponse(url=url, body=b"<html/>", request=Request(url))

    list(mw.process_spider_output(response, iter([]), _FakeDetailSpider()))

    assert mw.promoted == 0


def test_un_fallo_al_promover_no_mata_la_corrida(moto_s3):
    class _StorageQueFalla:
        def promote(self, key):
            raise RuntimeError("MinIO caido")

    mw = LandingPromotionMiddleware(storage=_StorageQueFalla())
    url = "https://www.autocity.com.ar/usados/x"
    request = Request(url)
    request.meta["s3_key"] = "ephemeral/autocity/2026-11-26/120000_abcd1234.html.gz"
    response = HtmlResponse(url=url, body=b"<html/>", request=request)
    spider = _FakeDetailSpider()

    salida = list(mw.process_spider_output(response, iter([]), spider))

    assert salida == []
    assert mw.promoted == 0
    assert any("no se pudo promover" in w for w in spider.logger.warnings)


def test_el_techo_acota_las_promociones_y_lo_dice(moto_s3):
    """Sin techo, un extractor roto convierte la muestra en una copia completa:
    el presupuesto de ~5,6 GiB asume el 1%, y al 10% serian ~56 GiB."""
    storage = _storage()
    mw = LandingPromotionMiddleware(storage=storage, max_promotions=2)
    spider = _FakeDetailSpider()

    for i in range(5):
        response, _ = _response_con_raw(storage, url=f"https://www.autocity.com.ar/usados/x-{i}")
        list(mw.process_spider_output(response, iter([]), spider))

    assert mw.promoted == 2
    assert any("techo de 2 promociones" in w for w in spider.logger.warnings)
    # Una sola vez, no una linea por response descartada.
    assert sum("techo de 2 promociones" in w for w in spider.logger.warnings) == 1


def test_el_techo_tiene_un_default_acotado():
    assert DEFAULT_MAX_PROMOTIONS_PER_RUN == 50


def test_storage_from_env_falla_explicito_sin_credenciales(monkeypatch):
    """wdxtkg5255: antes caia a credenciales viejas hardcodeadas
    ('car_tracker'/'car_tracker_minio', ya rotadas) si faltaba la env var -
    ahora falla explicito en vez de arrancar con una password en el codigo."""
    monkeypatch.delenv("LANDING_S3_ACCESS_KEY", raising=False)
    monkeypatch.delenv("LANDING_S3_SECRET_KEY", raising=False)

    with pytest.raises(RuntimeError, match="LANDING_S3_ACCESS_KEY"):
        storage_from_env()


def test_storage_from_env_funciona_con_las_credenciales_reales_seteadas(moto_s3, monkeypatch):
    # moto_s3 mockea el endpoint "real" de AWS que boto3 arma solo cuando no
    # se le pasa endpoint_url - sin esto, _ensure_bucket() intentaria conectar
    # de verdad contra AWS.
    monkeypatch.delenv("LANDING_S3_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("LANDING_S3_ACCESS_KEY", "real-key")
    monkeypatch.setenv("LANDING_S3_SECRET_KEY", "real-secret")
    monkeypatch.setenv("LANDING_S3_BUCKET", "car-tracker-raw")

    storage = storage_from_env()

    assert storage.bucket == "car-tracker-raw"
