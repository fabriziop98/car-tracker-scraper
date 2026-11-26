"""Downloader middleware que sube CADA response final (post-reintentos) al
landing zone en S3/MinIO, antes de que el spider intente parsearla. Si el
parser tiene un bug, el raw ya esta guardado - no hay que volver a scrapear
(wdxtkg30nm).

Prioridad mas baja que AntiBlockingMiddleware (350) a proposito: tiene que
correr DESPUES de que AntiBlockingMiddleware ya decidio si reintentar o no,
para guardar la response que realmente llega al spider, no un 429/503
intermedio que todavia se va a reintentar.

wdxtkg4ucj: el nivel de retencion se decide ACA, en el momento de subir, y
por eso es un muestreo deterministico sobre la URL y no una decision tomada
mas tarde: siendo un downloader middleware, esto corre ANTES de que el spider
parsee, asi que todavia no se sabe si la extraccion va a fallar. Lo que falla
se rescata despues promoviendolo - ver landing/promotion.py.
"""
from __future__ import annotations

from car_tracker_scraper.landing.storage import sample_pct_from_env, storage_from_env, tier_for_url
from car_tracker_scraper.version import PARSER_VERSION


class LandingZoneMiddleware:
    def __init__(self):
        self.storage = storage_from_env()
        self.sample_pct = sample_pct_from_env()

    @classmethod
    def from_crawler(cls, crawler):
        return cls()

    def process_response(self, request, response, spider):
        source = spider.name.split("_")[0]  # "mercadolibre_discovery" -> "mercadolibre"
        # request.url y no response.url: el muestreo tiene que ser estable para
        # el mismo aviso a lo largo del tiempo, y la URL que se agenda viene de
        # Discovery y no cambia. response.url puede diferir por un redirect y
        # moveria el mismo aviso de un lado al otro entre corridas.
        tier = tier_for_url(request.url, self.sample_pct)
        s3_key = self.storage.upload_raw(
            source=source, content=response.body, extension="html", tier=tier
        )
        request.meta["s3_key"] = s3_key
        request.meta["http_status"] = response.status
        request.meta["parser_version"] = PARSER_VERSION
        return response
