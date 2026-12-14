"""Item pipeline: publica cada ficha completa (ListingDetailItem) al exchange
`listings` como evento ListingObserved (wdxtkg30nn). Los ListingSummaryItem de
Discovery NO se publican - son solo candidatos para que el Detail spider los
visite, no una observacion completa (ver flujo end-to-end, doc de arquitectura
seccion 4.1: "D -->|payload estructurado| MQ", D = Parser de Detail Fetch).
"""
from __future__ import annotations

import json
import logging

from itemadapter import ItemAdapter
from twisted.internet import task

from car_tracker_scraper.items import ListingDetailItem
from car_tracker_scraper.queue_publish.publisher import ROUTING_KEY_OBSERVED, publisher_from_env

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1

# Bien por debajo de los 60s de heartbeat timeout de RabbitMQ (confirmado en
# produccion, wdxtkg3rpn) - un circuit breaker abierto o una racha de 403 sin
# items puede dejar el pipeline sin publicar nada por minutos, y
# pika.BlockingConnection no manda heartbeats por si sola sin que se la toque.
KEEPALIVE_INTERVAL_SECONDS = 20

# wdxtkg5254: campos de texto libre que vienen directo del HTML scrapeado de
# las 7 fuentes, sin ningun tope de longitud del lado de la fuente. Una
# pagina anormal (bug del sitio, o contenido adversarial) puede producir un
# valor mucho mas grande de lo esperado - se trunca ACA, antes de publicar,
# en vez de confiar en que el consumidor Java lo vaya a acotar.
MAX_FREE_TEXT_FIELD_CHARS = 2000
FREE_TEXT_FIELDS = (
    "title_raw",
    "subtitle_raw",
    "location_raw",
    "breadcrumb_raw",
    "seller_name",
    "province_raw",
    "model_raw",
    "version_raw",
)

# highlighted_specs_raw es una estructura variable por fuente (lista de pares
# de ML, dict de attributes de Motordil, lista plana de V6) - truncar texto
# adentro sin romper la forma que cada extractor Java espera no es seguro de
# hacer a ciegas. Se mide el tamanio serializado y, si se pasa del limite, se
# rechaza el campo entero (None) en vez de publicar una estructura cortada a
# la mitad que seria peor que no tener el dato.
MAX_HIGHLIGHTED_SPECS_JSON_CHARS = 20_000


def _truncate_free_text_fields(payload: dict, spider_name: str) -> None:
    for field_name in FREE_TEXT_FIELDS:
        value = payload.get(field_name)
        if isinstance(value, str) and len(value) > MAX_FREE_TEXT_FIELD_CHARS:
            logger.warning(
                "%s: campo %s truncado de %d a %d caracteres antes de publicar (source_listing_key=%s)",
                spider_name, field_name, len(value), MAX_FREE_TEXT_FIELD_CHARS, payload.get("source_listing_key"),
            )
            payload[field_name] = value[:MAX_FREE_TEXT_FIELD_CHARS]


def _reject_oversized_highlighted_specs(payload: dict, spider_name: str) -> None:
    value = payload.get("highlighted_specs_raw")
    if value is None:
        return
    serialized_length = len(json.dumps(value, default=str))
    if serialized_length > MAX_HIGHLIGHTED_SPECS_JSON_CHARS:
        logger.warning(
            "%s: highlighted_specs_raw descartado por tamanio (%d chars serializados, tope %d) antes de publicar "
            "(source_listing_key=%s)",
            spider_name, serialized_length, MAX_HIGHLIGHTED_SPECS_JSON_CHARS, payload.get("source_listing_key"),
        )
        payload["highlighted_specs_raw"] = None


class RabbitMQPublishPipeline:
    def open_spider(self, spider):
        self.publisher = publisher_from_env()
        self._keepalive_task = task.LoopingCall(self.publisher.keepalive)
        self._keepalive_task.start(KEEPALIVE_INTERVAL_SECONDS, now=False)

    def close_spider(self, spider):
        if self._keepalive_task.running:
            self._keepalive_task.stop()
        self.publisher.close()

    def process_item(self, item, spider):
        if isinstance(item, ListingDetailItem):
            payload = ItemAdapter(item).asdict()
            _truncate_free_text_fields(payload, spider.name)
            _reject_oversized_highlighted_specs(payload, spider.name)
            payload["schema_version"] = SCHEMA_VERSION
            self.publisher.publish(ROUTING_KEY_OBSERVED, payload)
        return item
