"""
Verificación de mercancía entrante con imágenes.

El análisis lo hace un servicio aparte (vision-service, PyTorch) porque PyTorch es pesado.
Aquí se llama a ese servicio y se combinan sus resultados en un veredicto para el encargado:

    ACEPTAR   estado correcto y (si se indicó) producto coincide, con confianza suficiente
    REVISAR   baja confianza o el producto parece otro: decide una persona
    RECHAZAR  la mercancía parece dañada con alta confianza

Variables de entorno:
    VISION_SERVICE_URL   p. ej. http://localhost:8001   (si falta, la función responde 503)
    VISION_API_KEY       clave compartida con el servicio (header X-API-Key)
    VISION_UMBRAL        confianza mínima para decidir sin revisión (por defecto 0.80)
    VISION_CLASE_OK / VISION_CLASE_DANADO   nombres de las clases del modelo "estado" (ok / danado)
"""
import os
from typing import Optional

import requests
from ninja.errors import HttpError

TIMEOUT_SEGUNDOS = 60  # el servicio puede estar "dormido" en el primer llamado


def _umbral() -> float:
    try:
        return float(os.getenv("VISION_UMBRAL", "0.8"))
    except ValueError:
        return 0.8


def combinar_veredicto(estado: Optional[dict], producto: Optional[dict], producto_esperado: Optional[str],
                       umbral: float, clase_ok: str = "ok", clase_danado: str = "danado") -> dict:
    """Lógica pura: une las predicciones de los modelos 'estado' y 'producto'."""
    rechazos, revisiones, info = [], [], []

    if estado:
        pred, conf = estado["prediccion"], estado["confianza"]
        if pred == clase_danado:
            if conf >= umbral:
                rechazos.append(f"La mercancía parece dañada ({conf:.0%} de confianza).")
            else:
                revisiones.append(f"Posible daño, pero con baja confianza ({conf:.0%}).")
        elif pred == clase_ok:
            if conf < umbral:
                revisiones.append(f"Estado aparentemente correcto, pero con baja confianza ({conf:.0%}).")
        else:
            revisiones.append(f"El modelo de estado devolvió una clase desconocida: '{pred}'.")

    coincide = None
    if producto:
        pred, conf = producto["prediccion"], producto["confianza"]
        if producto_esperado:
            coincide = (pred == producto_esperado) and conf >= umbral
            if pred != producto_esperado and conf >= umbral:
                revisiones.append(f"La imagen parece ser el producto '{pred}', no el esperado '{producto_esperado}'.")
            elif pred != producto_esperado:
                revisiones.append(f"No se pudo confirmar el producto esperado (confianza {conf:.0%}).")
            elif conf < umbral:
                revisiones.append(f"Coincide con el producto esperado, pero con baja confianza ({conf:.0%}).")
        else:
            info.append(f"Producto detectado: '{pred}' ({conf:.0%}).")

    if rechazos:
        veredicto = "RECHAZAR"
    elif revisiones:
        veredicto = "REVISAR"
    else:
        veredicto = "ACEPTAR"
    return {"veredicto": veredicto, "motivos": rechazos + revisiones + info,
            "estado": estado, "producto": producto, "coincide_producto": coincide, "umbral": umbral}


def _consultar_modelo(base_url: str, modelo: str, contenido: bytes, nombre: str, content_type: str):
    headers = {}
    if os.getenv("VISION_API_KEY"):
        headers["X-API-Key"] = os.getenv("VISION_API_KEY")
    try:
        r = requests.post(f"{base_url.rstrip('/')}/verificar", params={"modelo": modelo}, headers=headers,
                          files={"file": (nombre, contenido, content_type)}, timeout=TIMEOUT_SEGUNDOS)
    except requests.RequestException as exc:
        raise HttpError(503, f"No se pudo contactar el servicio de visión: {exc}")
    if r.status_code == 404:
        return None  # ese modelo todavía no está entrenado
    if r.status_code in (400, 413):
        raise HttpError(400, r.json().get("detail", "Imagen no válida"))
    if r.status_code != 200:
        raise HttpError(502, f"El servicio de visión respondió {r.status_code}.")
    return r.json()


def verificar_mercancia(contenido: bytes, nombre: str, content_type: str, producto_esperado: Optional[str]) -> dict:
    base_url = os.getenv("VISION_SERVICE_URL")
    if not base_url:
        raise HttpError(503, "El servicio de verificación de imágenes no está configurado (VISION_SERVICE_URL).")

    estado = _consultar_modelo(base_url, "estado", contenido, nombre, content_type)
    producto = _consultar_modelo(base_url, "producto", contenido, nombre, content_type)
    if estado is None and producto is None:
        raise HttpError(503, "Todavía no hay modelos entrenados en el servicio de visión.")

    return combinar_veredicto(estado, producto, producto_esperado, _umbral(),
                              os.getenv("VISION_CLASE_OK", "ok"), os.getenv("VISION_CLASE_DANADO", "danado"))
