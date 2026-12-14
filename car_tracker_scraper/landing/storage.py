"""Landing zone: subir el HTML/JSON crudo a S3/MinIO, particionado por
nivel de retencion / fuente / fecha (wdxtkg30nm, wdxtkg4ucj).

El habito original era guardar SIEMPRE todo: "este unico habito te va a
salvar por lo menos tres veces el primer ano". Era la decision correcta para
la Fase 1 y lo que cambio es la escala - medido en el VPS el 2026-11-24,
37 GiB y 306.706 objetos, el 58% del disco, con la tasa diaria SUBIENDO
(5,6 GiB/dia el 18-11, 6,2 el 24-11). Contra una tasa creciente una ventana
fija de N dias no acota nada: los dias que expiran son mas chicos que los que
entran, asi que el bucket crece con la ventana intacta.

Desde wdxtkg4ucj el key arranca con el nivel de retencion, y es el PREFIJO
lo que decide cuanto vive el objeto (las reglas de lifecycle filtran por el):

    keep/{source}/{YYYY-MM-DD}/...        90 dias - la muestra
    ephemeral/{source}/{YYYY-MM-DD}/...    2 dias - todo el resto

O sea que el s3_key dice en que nivel esta el objeto sin necesidad de una
columna nueva del lado de la ingesta, que lo sigue tratando como opaco.

MinIO habla la misma API que S3 (boto3 sirve para ambos) - pasar a S3/R2
real el dia de manana es solo cambiar el endpoint_url, no el codigo.
"""
from __future__ import annotations

import gzip
import os
import uuid
import zlib
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

#: Nivel de los objetos que se conservan 90 dias (la muestra + lo promovido).
TIER_KEEP = "keep"
#: Nivel de los objetos que se conservan 2 dias (todo el resto).
TIER_EPHEMERAL = "ephemeral"
#: Los unicos dos niveles que este modulo puede generar. Las reglas de
#: lifecycle de `minio/apply-lifecycle.sh` (repo car-tracker) tienen que
#: cubrirlos a los dos; hay un test de cada lado que lo afirma, porque un
#: prefijo sin regla no expira NUNCA y el sintoma seria "el disco no baja".
TIERS = (TIER_KEEP, TIER_EPHEMERAL)

DEFAULT_SAMPLE_PCT = 1


def tier_for_url(url: str, sample_pct: int) -> str:
    """Decide el nivel de retencion de una URL.

    Deterministico y sobre la URL a proposito, no aleatorio: el mismo aviso
    cae siempre del mismo lado, asi que la muestra permite seguir UNA unidad
    a lo largo del tiempo. Un `random()` daria la misma proporcion y seria
    inutil para eso - se tendria un dia suelto de cada aviso en vez de la
    serie de unos pocos.

    crc32 y no hash() porque `hash()` de str esta salteado por PYTHONHASHSEED
    en cada proceso: el mismo aviso caeria de un lado distinto en cada corrida,
    que es exactamente lo que este determinismo existe para evitar.
    """
    if sample_pct >= 100:
        return TIER_KEEP
    if sample_pct <= 0:
        return TIER_EPHEMERAL
    return TIER_KEEP if zlib.crc32(url.encode("utf-8")) % 100 < sample_pct else TIER_EPHEMERAL


def sample_pct_from_env() -> int:
    raw = os.environ.get("LANDING_SAMPLE_PCT", "")
    if not raw.strip():
        return DEFAULT_SAMPLE_PCT
    try:
        return int(raw)
    except ValueError:
        # Un valor basura no puede degradar en silencio al 0% (dejaria el
        # nivel de 90 dias vacio sin que nada avise) ni al 100% (el problema
        # de disco que este ticket viene a arreglar). Cae al default.
        return DEFAULT_SAMPLE_PCT


class LandingZoneStorage:
    def __init__(
        self,
        endpoint_url: str | None,
        access_key: str,
        secret_key: str,
        bucket: str,
        region: str = "us-east-1",
    ):
        self.bucket = bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
        )
        self._ensure_bucket()

    def _ensure_bucket(self) -> None:
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError:
            self.client.create_bucket(Bucket=self.bucket)

    def upload_raw(
        self,
        source: str,
        content: bytes,
        extension: str,
        fetched_at: datetime | None = None,
        tier: str = TIER_EPHEMERAL,
    ) -> str:
        """Comprime `content` con gzip y lo sube a `{tier}/{source}/{YYYY-MM-DD}/...`.

        Devuelve el s3_key resultante (lo que despues va a `raw_payload.s3_key`
        en Postgres, del lado de la ingesta Spring Boot).

        El default es `ephemeral` y no `keep` a proposito: si alguien agrega
        una llamada nueva y se olvida del parametro, el objeto expira a los 2
        dias - se pierde un raw. Al revez (default `keep`) el olvido llenaria
        el disco a 90 dias por objeto, que es el modo de falla caro.
        """
        if tier not in TIERS:
            raise ValueError(f"tier desconocido: {tier!r} (esperaba uno de {TIERS})")
        fetched_at = fetched_at or datetime.now(timezone.utc)
        key = (
            f"{tier}/{source}/{fetched_at:%Y-%m-%d}/"
            f"{fetched_at:%H%M%S}_{uuid.uuid4().hex[:8]}.{extension}.gz"
        )
        self.client.put_object(Bucket=self.bucket, Key=key, Body=gzip.compress(content))
        return key

    def promote(self, s3_key: str) -> str:
        """Mueve un objeto de `ephemeral/` a `keep/` para que viva 90 dias.

        COPIA, no mueve: el original se deja expirar solo por su propia regla
        de lifecycle. Borrarlo seria un DELETE por cada fallo de extraccion
        contra el mismo MinIO que esta recibiendo ~51.000 PUTs por dia, a
        cambio de liberar 2 dias de un objeto de ~126 KB. No vale.

        Es un copy server-side (`copy_object`): no baja ni vuelve a subir los
        bytes. Solo funciona mientras el objeto siga existiendo, o sea dentro
        de su ventana de 2 dias - que es exactamente para que estan esos 2
        dias y no cero.

        Devuelve el key en `keep/`. Si ya estaba ahi (cayo en la muestra),
        devuelve el mismo key sin tocar nada.
        """
        if s3_key.startswith(f"{TIER_KEEP}/"):
            return s3_key
        if not s3_key.startswith(f"{TIER_EPHEMERAL}/"):
            # Layout viejo (pre-wdxtkg4ucj, sin prefijo de nivel) o algo
            # inesperado: no hay un `keep/` equivalente al que copiarlo y
            # adivinarlo crearia un key que ninguna regla cubre.
            raise ValueError(f"s3_key sin prefijo de nivel conocido: {s3_key!r}")
        target = f"{TIER_KEEP}/{s3_key[len(TIER_EPHEMERAL) + 1:]}"
        self.client.copy_object(
            Bucket=self.bucket,
            Key=target,
            CopySource={"Bucket": self.bucket, "Key": s3_key},
        )
        return target


def _required_env(name: str) -> str:
    """wdxtkg5255: sin esto, una env var faltante caia a una credencial vieja
    hardcodeada (ya rotada, inerte hoy) en vez de fallar explicito - una
    password en el codigo sin necesidad, aunque no sea explotable ahora."""
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Falta la variable de entorno {name} - no hay fallback valido para esto")
    return value


def storage_from_env() -> LandingZoneStorage:
    return LandingZoneStorage(
        endpoint_url=os.environ.get("LANDING_S3_ENDPOINT_URL") or None,
        access_key=_required_env("LANDING_S3_ACCESS_KEY"),
        secret_key=_required_env("LANDING_S3_SECRET_KEY"),
        bucket=os.environ.get("LANDING_S3_BUCKET", "car-tracker-raw"),
    )
