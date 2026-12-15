from modelos.models import (
    Categoria, Proveedor, Producto, EntradaProducto, RecetaInsumo,
    MovimientoInventario,
)
from ninja.errors import HttpError
from django.db import transaction
from django.utils import timezone

# --- CATEGORIAS ---
def crear_categoria(datos):
    return Categoria.objects.create(**datos.dict())

# --- PROVEEDORES ---
def crear_proveedor(datos):
    return Proveedor.objects.create(**datos.dict())

# --- PRODUCTOS ---
def crear_producto(datos):
    categoria = None
    if datos.categoria_id:
        categoria = Categoria.objects.get(codigo=datos.categoria_id)
    
    return Producto.objects.create(
        dni_producto=datos.dni_producto,
        nombre=datos.nombre,
        descripcion=datos.descripcion,
        precio=datos.precio,
        stock=datos.stock,
        es_insumo=datos.es_insumo,
        categoria=categoria
    )


def descontar_insumos_produccion(insumos_receta, nombre_plato):
    consumos = insumos_receta
    for insumo, cantidad in consumos:
        if insumo.eliminado:
            raise HttpError(400, f"El insumo '{insumo.nombre}' ya no está disponible.")
        if insumo.stock < cantidad:
            raise HttpError(
                400,
                f"Stock insuficiente para agregar las unidades de '{nombre_plato}' al menú. "
                f"Se requieren {cantidad} de '{insumo.nombre}' y hay {insumo.stock}."
            )

    for insumo, cantidad in consumos:
        insumo.stock -= cantidad
        insumo.save(update_fields=["stock"])
        MovimientoInventario.objects.create(
            producto=insumo,
            tipo=MovimientoInventario.Tipo.SALIDA,
            cantidad=cantidad,
            motivo="Salida de inventario al menú",
        )


def calcular_unidades_producibles(insumos_receta):
    if not insumos_receta:
        return 0
    return min(cantidad for _, cantidad in insumos_receta)


def crear_plato_con_insumos(datos):
    with transaction.atomic():
        categoria = None
        if datos.categoria_id:
            categoria = Categoria.objects.get(codigo=datos.categoria_id)

        insumos_por_id = {}
        if datos.insumos:
            for item in datos.insumos:
                cant = int(item.cantidad)
                if cant <= 0:
                    raise HttpError(400, "La cantidad de cada insumo debe ser mayor que cero.")
                try:
                    insumo = Producto.objects.select_for_update().get(
                        dni_producto=item.producto_id, es_insumo=True, eliminado=False
                    )
                except Producto.DoesNotExist:
                    raise HttpError(404, f"El insumo con código '{item.producto_id}' no existe en el inventario.")
                if insumo.dni_producto in insumos_por_id:
                    anterior, cantidad_anterior = insumos_por_id[insumo.dni_producto]
                    insumos_por_id[insumo.dni_producto] = (anterior, cantidad_anterior + cant)
                else:
                    insumos_por_id[insumo.dni_producto] = (insumo, cant)
        insumos_receta = list(insumos_por_id.values())
        if not insumos_receta:
            raise HttpError(400, "Agrega al menos un insumo para transferir unidades al menú.")
        unidades_producibles = calcular_unidades_producibles(insumos_receta)
        if unidades_producibles <= 0:
            raise HttpError(400, "La cantidad de unidades debe ser mayor que cero.")
        descontar_insumos_produccion(insumos_receta, datos.nombre.strip())

        plato = Producto.objects.create(
            dni_producto=datos.dni_producto,
            nombre=datos.nombre.strip(),
            descripcion=datos.descripcion or '',
            precio=datos.precio,
            stock=unidades_producibles,
            es_insumo=False,
            categoria=categoria
        )

        for insumo, cant in insumos_receta:
            RecetaInsumo.objects.create(
                plato=plato,
                insumo=insumo,
                cantidad=cant
            )

        return plato

def actualizar_producto(id_producto, datos):
    with transaction.atomic():
        producto = Producto.objects.select_for_update().get(dni_producto=id_producto)
        datos_dict = datos.dict(exclude_unset=True)
        stock_objetivo = datos_dict.pop("stock", None)
        if stock_objetivo is not None:
            if stock_objetivo < 0:
                raise HttpError(400, "Las unidades disponibles no pueden ser negativas.")
            producto.stock = stock_objetivo

        # Si se especificaron insumos para la receta del plato
        if 'insumos' in datos_dict:
            nuevos_insumos = datos_dict.pop('insumos')
            if nuevos_insumos is not None:
                producto.ingredientes_receta.all().delete()

                insumos_por_id = {}
                for item in nuevos_insumos:
                    cant = int(item['cantidad'] if isinstance(item, dict) else item.cantidad)
                    prod_id = str(item['producto_id'] if isinstance(item, dict) else item.producto_id)
                    if cant <= 0:
                        raise HttpError(400, "La cantidad de cada insumo debe ser mayor que cero.")
                    try:
                        insumo = Producto.objects.select_for_update().get(
                            dni_producto=prod_id, es_insumo=True, eliminado=False
                        )
                    except Producto.DoesNotExist:
                        raise HttpError(404, f"Insumo con código '{prod_id}' no encontrado.")

                    if insumo.dni_producto in insumos_por_id:
                        anterior, cantidad_anterior = insumos_por_id[insumo.dni_producto]
                        insumos_por_id[insumo.dni_producto] = (anterior, cantidad_anterior + cant)
                    else:
                        insumos_por_id[insumo.dni_producto] = (insumo, cant)

                for insumo, cant in insumos_por_id.values():
                    RecetaInsumo.objects.create(
                        plato=producto,
                        insumo=insumo,
                        cantidad=cant
                    )
                if not producto.es_insumo:
                    if not insumos_por_id:
                        raise HttpError(400, "Agrega al menos un insumo para transferir unidades al menú.")
                    receta_actual = [
                        (insumo, cantidad)
                        for insumo, cantidad in insumos_por_id.values()
                    ]
                    unidades_producibles = calcular_unidades_producibles(receta_actual)
                    if unidades_producibles <= 0:
                        raise HttpError(400, "La cantidad de unidades debe ser mayor que cero.")
                    descontar_insumos_produccion(receta_actual, producto.nombre)
                    producto.stock += unidades_producibles

        # Actualizar atributos regulares
        for attr, value in datos_dict.items():
            if attr == "categoria_id":
                if value:
                    producto.categoria = Categoria.objects.get(codigo=value)
                else:
                    producto.categoria = None
            else:
                setattr(producto, attr, value)

        producto.save()
        return producto

def formatear_producto(producto):
    ingredientes = []
    if not producto.es_insumo:
        recetas = producto.ingredientes_receta.select_related('insumo').all()
        for rec in recetas:
            ingredientes.append({
                "producto_id": str(rec.insumo.dni_producto),
                "nombre": rec.insumo.nombre,
                "cantidad": rec.cantidad
            })

    return {
        "dni_producto": str(producto.dni_producto),
        "idProducto": str(producto.dni_producto),
        "nombre": producto.nombre,
        "descripcion": producto.descripcion or "",
        "precio": float(producto.precio),
        "stock": producto.stock,
        "es_insumo": producto.es_insumo,
        "categoria_id": producto.categoria.codigo if producto.categoria else None,
        "categoria_nombre": producto.categoria.nombre if producto.categoria else None,
        "ingredientes": ingredientes
    }

# --- ENTRADAS ---
def registrar_entrada(datos):
    with transaction.atomic():
        producto = Producto.objects.get(dni_producto=datos.producto_id, eliminado=False)
        proveedor = Proveedor.objects.get(nit=datos.proveedor_id, eliminado=False)
        
        costo_total = datos.cantidad * datos.precio_compra_unidad
        
        # Crear la entrada
        entrada = EntradaProducto.objects.create(
            cantidad=datos.cantidad,
            precio_compra_unidad=datos.precio_compra_unidad,
            costo_total=costo_total,
            fechaEntrada=timezone.now().date(),
            proveedor=proveedor,
            producto=producto
        )
        
        # Actualizar el stock sumando la nueva cantidad
        producto.stock += datos.cantidad
        producto.save()
        
        return entrada

def formatear_entrada(entrada):
    return {
        "idEntrada": entrada.idEntrada,
        "cantidad": entrada.cantidad,
        "precio_compra_unidad": float(entrada.precio_compra_unidad),
        "costo_total": float(entrada.costo_total),
        "fechaEntrada": entrada.fechaEntrada,
        "proveedor_id": entrada.proveedor.nit,
        "proveedor_nombre": entrada.proveedor.nombre,
        "producto_id": entrada.producto.dni_producto,
        "producto_nombre": entrada.producto.nombre
    }
