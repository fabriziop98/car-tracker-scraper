"""Spider middleware que rescata el HTML de lo que no se pudo extraer
(wdxtkg4ucj): si un spider de Detail procesa una response y no emite ni un
item, su raw se promueve de `ephemeral/` (2 dias) a `keep/` (90 dias).

POR QUE UN SPIDER MIDDLEWARE Y NO LOS SPIDERS. El camino de fallo esta
repartido en siete spiders de Detail o mas, cada uno con su propio
`logger.warning` y su `return`. Tocar siete sitios significa que el octavo se
va a olvidar - y "una fuente nueva se olvido de un paso" ya costo perdida de
datos dos veces en este proyecto (el scheduler Detail-less, 6 dias; kavak y
deruedas, 36). `process_spider_output` es UN punto de control y cubre a los
spiders futuros sin que nadie se acuerde de nada.

SOLO LOS *_detail. Los spiders de Discovery emiten Requests y no items, asi
que para ellos "cero items" es el caso normal y promover seria promover todo.

POR QUE HAY UN TECHO. "Cero items" tambien pasa en un skip deliberado -
autocity_detail, por ejemplo, descarta las unidades que no son del segmento
usado, y eso no es una falla. Sin techo, un extractor roto (o un skip
frecuente y legitimo) promoveria una fraccion grande del volumen de Detail y
`keep/` dejaria de ser una muestra: el presupuesto de ~5,6 GiB a 90 dias
asume el 1%, y al 10% serian ~56 GiB, o sea el problema de disco que este
ticket viene a resolver, de vuelta y por la puerta de atras.

El techo no pierde nada util: para diagnosticar un extractor roto alcanzan un
punado de ejemplos, no una copia de cada pagina. Y cuando se alcanza se
loguea, para que "dejamos de promover" sea una senal visible y no un silencio.
"""
from __future__ import annotations

import os

from scrapy import Request

from car_tracker_scraper.landing.storage import storage_from_env

DEFAULT_MAX_PROMOTIONS_PER_RUN = 50


def max_promotions_from_env() -> int:
    raw = os.environ.get("LANDING_PROMOTE_MAX_PER_RUN", "")
    if not raw.strip():
        return DEFAULT_MAX_PROMOTIONS_PER_RUN
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_MAX_PROMOTIONS_PER_RUN


class LandingPromotionMiddleware:
    def __init__(self, storage=None, max_promotions: int | None = None):
        self._storage = storage
        self.max_promotions = (
            max_promotions if max_promotions is not None else max_promotions_from_env()
        )
        self.promoted = 0
        self._cap_logged = False

    @classmethod
    def from_crawler(cls, crawler):
        return cls()

    @property
    def storage(self):
        # Perezoso a proposito: este middleware se instancia para TODO spider,
        # incluidos los de Discovery, que nunca promueven nada. Construir el
        # cliente de boto3 en __init__ obligaria a tener MinIO alcanzable para
        # correr un spider que no lo necesita.
        if self._storage is None:
            self._storage = storage_from_env()
        return self._storage

    def process_spider_output(self, response, result, spider):
        if not spider.name.endswith("_detail"):
            return result
        return self._contar_y_promover(response, result, spider)

    def _contar_y_promover(self, response, result, spider):
        items = 0
        for entry in result:
            # Un Request no es una extraccion: un detail spider que pagina o
            # sigue un link sigue sin haber extraido el aviso de ESTA response.
            if not isinstance(entry, Request):
                items += 1
            yield entry

        if items:
            return

        s3_key = response.meta.get("s3_key")
        if not s3_key:
            # Sin landing zone configurado (o una response que no paso por el
            # downloader middleware) no hay nada que promover.
            return

        if self.promoted >= self.max_promotions:
            if not self._cap_logged:
                spider.logger.warning(
                    "landing: techo de %d promociones alcanzado en esta corrida, "
                    "el resto del HTML sin extraer expira a los 2 dias (LANDING_PROMOTE_MAX_PER_RUN)",
                    self.max_promotions,
                )
                self._cap_logged = True
            return

        try:
            target = self.storage.promote(s3_key)
        except Exception as exc:
            # Que no se pueda guardar el raw no puede matar la corrida: lo que
            # importa es el dato scrapeado, esto es su forense.
            spider.logger.warning("landing: no se pudo promover %s: %s", s3_key, exc)
            return

        self.promoted += 1
        spider.logger.info(
            "landing: sin items para %s, raw promovido a 90 dias (%s)", response.url, target
        )
