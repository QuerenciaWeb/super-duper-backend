from typing import List

from django.db import transaction
from ninja import Router, Schema
from ninja.errors import HttpError

from modelos.models import Factura, Producto, Proveedor
from rutas.auth import AuthBearer

papelera_router = Router()


class ElementoRestaurar(Schema):
    tipo: str
    id: str


class RestaurarRequest(Schema):
    elementos: List[ElementoRestaurar]


def verificar_admin(request):
    if request.auth.tipo_usuario != "administrador":
        raise HttpError(403, "Se requieren permisos de administrador.")


@papelera_router.get("/", auth=AuthBearer())
def listar_elementos_eliminados(request):
    verificar_admin(request)
    elementos = []

    for factura in Factura.objects.filter(eliminado=True).order_by("-idFactura"):
        elementos.append({
            "tipo": "factura",
            "id": str(factura.idFactura),
            "nombre": factura.numero_factura or f"ID-{factura.idFactura}",
            "detalle": factura.razon_social or "Cliente sin nombre",
        })

    for producto in Producto.objects.filter(eliminado=True).order_by("nombre"):
        elementos.append({
            "tipo": "producto",
            "id": producto.dni_producto,
            "nombre": producto.nombre,
            "detalle": "Insumo" if producto.es_insumo else "Plato del menú",
        })

    for proveedor in Proveedor.objects.filter(eliminado=True).order_by("nombre"):
        elementos.append({
            "tipo": "proveedor",
            "id": proveedor.nit,
            "nombre": proveedor.nombre,
            "detalle": f"NIT: {proveedor.nit}",
        })

    return elementos


@papelera_router.post("/restaurar", auth=AuthBearer())
def restaurar_elementos(request, datos: RestaurarRequest):
    verificar_admin(request)
    if not datos.elementos:
        raise HttpError(400, "Selecciona al menos un elemento para restaurar.")

    modelos = {
        "factura": (Factura, "idFactura"),
        "producto": (Producto, "dni_producto"),
        "proveedor": (Proveedor, "nit"),
    }

    with transaction.atomic():
        for elemento in datos.elementos:
            if elemento.tipo not in modelos:
                raise HttpError(400, f"Tipo de elemento no válido: {elemento.tipo}")

            modelo, campo_id = modelos[elemento.tipo]
            valor_id = elemento.id
            if elemento.tipo == "factura":
                try:
                    valor_id = int(valor_id)
                except ValueError:
                    raise HttpError(400, f"Identificador de factura no válido: {elemento.id}")

            try:
                registro = modelo.objects.get(**{campo_id: valor_id, "eliminado": True})
            except modelo.DoesNotExist:
                raise HttpError(404, f"No se encontró el elemento eliminado: {elemento.id}")

            registro.eliminado = False
            registro.save(update_fields=["eliminado"])

    return {"success": True, "restaurados": len(datos.elementos)}
