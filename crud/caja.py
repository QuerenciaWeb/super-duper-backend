import os
from datetime import date, timedelta
from django.db import transaction
from django.utils import timezone
from django.core.mail import send_mail
from django.http import Http404

from modelos.models import (
    Producto, Pedido, DetallePedido, Factura, Facturacion, Categoria,
    MovimientoInventario,
)
from esquemas.caja import PedidoCreate, PedidoUpdate
from core.wompi_utils import generar_firma_integridad, WOMPI_PUB_KEY


def registrar_movimiento_inventario(producto, pedido, tipo, cantidad, motivo):
    if cantidad > 0:
        MovimientoInventario.objects.create(
            producto=producto,
            pedido=pedido,
            tipo=tipo,
            cantidad=cantidad,
            motivo=motivo,
        )


def obtener_consumos_detalle(producto, cantidad):
    return [{"producto_id": str(producto.dni_producto), "cantidad": cantidad}]


def descontar_stock_detalle(detalle, motivo):
    consumos = detalle.consumos_insumos or [
        {"producto_id": str(detalle.producto_id), "cantidad": detalle.cantidad}
    ]
    ids_producto = sorted({consumo["producto_id"] for consumo in consumos})
    productos = {
        producto.dni_producto: producto
        for producto in Producto.objects.select_for_update()
        .filter(dni_producto__in=ids_producto, eliminado=False)
        .order_by("dni_producto")
    }

    for consumo in consumos:
        producto = productos.get(consumo["producto_id"])
        if producto is None:
            raise ValueError(f"El insumo {consumo['producto_id']} ya no está disponible.")
        if producto.stock < consumo["cantidad"]:
            raise ValueError(
                f"Stock insuficiente para {producto.nombre}. "
                f"Disponible: {producto.stock}, requerido: {consumo['cantidad']}."
            )

    for consumo in consumos:
        producto = productos[consumo["producto_id"]]
        producto.stock -= consumo["cantidad"]
        producto.save(update_fields=["stock"])
        registrar_movimiento_inventario(
            producto,
            detalle.pedido,
            MovimientoInventario.Tipo.SALIDA,
            consumo["cantidad"],
            motivo,
        )


def devolver_stock_detalle(detalle):
    consumos = detalle.consumos_insumos or [
        {"producto_id": str(detalle.producto_id), "cantidad": detalle.cantidad}
    ]
    ids_producto = sorted({consumo["producto_id"] for consumo in consumos})
    productos = {
        producto.dni_producto: producto
        for producto in Producto.objects.select_for_update()
        .filter(dni_producto__in=ids_producto)
        .order_by("dni_producto")
    }
    if len(productos) != len(ids_producto):
        raise ValueError("No se pudo devolver el stock: falta un producto del pedido.")

    for consumo in consumos:
        producto = productos[consumo["producto_id"]]
        producto.stock += consumo["cantidad"]
        producto.save(update_fields=["stock"])


def crear_detalle_pedido(pedido, producto, cantidad, cliente, cedula_cliente, consumir_stock=True):
    detalle = DetallePedido.objects.create(
        cantidad=cantidad,
        subtotal=producto.precio * cantidad,
        cliente=cliente,
        cedulaCliente=cedula_cliente,
        pedido=pedido,
        producto=producto,
        consumos_insumos=obtener_consumos_detalle(producto, cantidad),
    )
    if consumir_stock:
        descontar_stock_detalle(detalle, "Venta")
    return detalle


def crear_pedido_crud(datos: PedidoCreate, usuario):
    with transaction.atomic():
        nuevo_pedido = Pedido.objects.create(
            fecha=timezone.now().date(),
            estado="Pendiente",
            responsableRecepcion=datos.responsableRecepcion,
            direccionEnvio=datos.direccionEnvio,
            distancia_km=datos.distancia_km or 0.0,
            costo_envio=datos.costo_envio or 0,
            usuario=usuario
        )
        
        total_pedido = float(datos.costo_envio or 0)
        for det in datos.detalles:
            try:
                producto = Producto.objects.select_for_update().get(
                    dni_producto=det.producto_id, eliminado=False, es_insumo=False
                )
            except Producto.DoesNotExist:
                raise ValueError(f"Producto con ID {det.producto_id} no existe.")
            
            subtotal = producto.precio * det.cantidad
            total_pedido += float(subtotal)
            crear_detalle_pedido(
                nuevo_pedido,
                producto,
                det.cantidad,
                datos.cliente,
                datos.cedulaCliente,
            )
            
        # Generar firma para el widget Wompi (monto en centavos)
        monto_centavos = int(total_pedido * 100)
        referencia = f"PEDIDO-{nuevo_pedido.idPedido}-{int(timezone.now().timestamp())}"
        firma = generar_firma_integridad(referencia, monto_centavos)
        
        # Guardar info básica en el pedido para pasarela
        url_checkout = f"https://checkout.wompi.co/p/?public-key={WOMPI_PUB_KEY}&currency=COP&amount-in-cents={monto_centavos}&reference={referencia}&signature:integrity={firma}"
        
        nuevo_pedido.wompi_payment_url = url_checkout
        nuevo_pedido.wompi_transaction_id = referencia # Usaremos esto para validar en el webhook
        nuevo_pedido.save()

        return nuevo_pedido

def actualizar_pedido_crud(pedido_id: int, datos: PedidoUpdate):
    with transaction.atomic():
        try:
            pedido = Pedido.objects.select_for_update().get(idPedido=pedido_id)
        except Pedido.DoesNotExist:
            raise Http404("Pedido no encontrado")
            
        estado_previo = pedido.estado

        # Actualizar campos de cabecera si vienen especificados
        if datos.responsableRecepcion is not None:
            pedido.responsableRecepcion = datos.responsableRecepcion.strip()
        if datos.direccionEnvio is not None:
            pedido.direccionEnvio = datos.direccionEnvio.strip()
        if datos.distancia_km is not None:
            pedido.distancia_km = float(datos.distancia_km)
        if datos.costo_envio is not None:
            pedido.costo_envio = float(datos.costo_envio)
        if datos.estado is not None:
            nuevo_estado = datos.estado.strip()
            if nuevo_estado == "Cancelado" and estado_previo != "Cancelado" and datos.detalles is None:
                for d in pedido.detalles.all():
                    devolver_stock_detalle(d)
            elif estado_previo == "Cancelado" and nuevo_estado != "Cancelado" and datos.detalles is None:
                for d in pedido.detalles.all():
                    descontar_stock_detalle(d, "Venta")
            pedido.estado = nuevo_estado

        # Determinar nombre y cédula del cliente
        cliente_actual = datos.cliente
        if not cliente_actual:
            primer_det = pedido.detalles.first()
            cliente_actual = primer_det.cliente if primer_det else "Cliente General"

        cedula_actual = datos.cedulaCliente
        if not cedula_actual:
            primer_det = pedido.detalles.first()
            cedula_actual = primer_det.cedulaCliente if primer_det else 0

        # Si no se cambiaron los detalles de productos, actualizar cliente y cédula en los detalles existentes
        if datos.detalles is None:
            if datos.cliente is not None or datos.cedulaCliente is not None:
                for d in pedido.detalles.all():
                    if datos.cliente is not None:
                        d.cliente = cliente_actual
                    if datos.cedulaCliente is not None:
                        d.cedulaCliente = cedula_actual
                    d.save()
        else:
            # Se proporcionaron nuevos detalles de productos
            # 1. Revertir el stock de los productos anteriores si el pedido no estaba cancelado
            if estado_previo != "Cancelado":
                for d in pedido.detalles.all():
                    devolver_stock_detalle(d)

            # Eliminar detalles previos
            pedido.detalles.all().delete()

            # 2. Validar y descontar stock para los nuevos productos (si el nuevo estado no es Cancelado)
            for det in datos.detalles:
                try:
                    producto = Producto.objects.select_for_update().get(
                        dni_producto=det.producto_id, eliminado=False, es_insumo=False
                    )
                except Producto.DoesNotExist:
                    raise ValueError(f"El producto con ID {det.producto_id} no existe.")

                crear_detalle_pedido(
                    pedido,
                    producto,
                    det.cantidad,
                    cliente_actual,
                    cedula_actual,
                    consumir_stock=pedido.estado != "Cancelado",
                )

        # Recalcular el total general y regenerar el enlace Wompi
        total_items = sum(float(d.subtotal) for d in pedido.detalles.all())
        total_pedido = total_items + float(pedido.costo_envio or 0)

        monto_centavos = int(total_pedido * 100)
        referencia = f"PEDIDO-{pedido.idPedido}-{int(timezone.now().timestamp())}"
        firma = generar_firma_integridad(referencia, monto_centavos)
        url_checkout = f"https://checkout.wompi.co/p/?public-key={WOMPI_PUB_KEY}&currency=COP&amount-in-cents={monto_centavos}&reference={referencia}&signature:integrity={firma}"
        pedido.wompi_payment_url = url_checkout
        pedido.wompi_transaction_id = referencia
        pedido.save()

        return pedido

def formatear_pedido_response(pedido):
    detalles = []
    total = 0
    for d in pedido.detalles.all():
        detalles.append({
            "idDetalle": d.idDetalle,
            "producto_id": d.producto.dni_producto,
            "producto_nombre": d.producto.nombre,
            "cantidad": d.cantidad,
            "subtotal": float(d.subtotal),
            "cliente": d.cliente,
            "cedulaCliente": d.cedulaCliente
        })
        total += float(d.subtotal)
        
    return {
        "idPedido": pedido.idPedido,
        "fecha": pedido.fecha,
        "estado": pedido.estado,
        "responsableRecepcion": pedido.responsableRecepcion,
        "direccionEnvio": pedido.direccionEnvio,
        "distancia_km": pedido.distancia_km,
        "costo_envio": float(pedido.costo_envio),
        "usuario_id": pedido.usuario.dni,
        "total": total + float(pedido.costo_envio),
        "detalles": detalles,
        "factura_generada": pedido.facturas.filter(eliminado=False).exists(),
        "wompi_transaction_id": pedido.wompi_transaction_id,
        "wompi_payment_url": pedido.wompi_payment_url
    }

def enviar_pedido_proveedor(pedido_id: int):
    pedido = Pedido.objects.get(idPedido=pedido_id)
    # Simulación de correo al proveedor
    detalles = pedido.detalles.all()
    lista_items = "\\n".join([f"- {d.cantidad}x {d.producto.nombre}" for d in detalles])
    
    mensaje = f"Estimado Proveedor,\\n\\nSe solicita el siguiente pedido (#{pedido.idPedido}):\\n{lista_items}\\n\\nResponsable de Recepción: {pedido.responsableRecepcion}\\n\\nGracias."
    try:
        send_mail(
            subject=f"Nuevo Pedido #{pedido.idPedido} - La Querencia",
            message=mensaje,
            from_email="admin@laquerencia.com",
            recipient_list=["proveedor@ejemplo.com"],
            fail_silently=True
        )
        pedido.estado = "En Proceso"
        pedido.save()
        return True
    except Exception as e:
        return False

def generar_factura_pedido(pedido_id: int):
    with transaction.atomic():
        pedido = Pedido.objects.get(idPedido=pedido_id)
        existente = pedido.facturas.filter(eliminado=False).first()
        if existente:
            return existente

        subtotal_items = sum((d.subtotal for d in pedido.detalles.all()), 0)
        costo_envio = pedido.costo_envio or 0
        subtotal_total = subtotal_items + costo_envio
        primer_det = pedido.detalles.first()

        consecutivo = Factura.objects.count() + 1
        numero_factura = f"FAC-{consecutivo:04d}"
        while Factura.objects.filter(numero_factura=numero_factura).exists():
            consecutivo += 1
            numero_factura = f"FAC-{consecutivo:04d}"

        factura = Factura.objects.create(
            numero_factura=numero_factura,
            nit_cliente=str(primer_det.cedulaCliente) if primer_det and primer_det.cedulaCliente else "222222222222",
            razon_social=(primer_det.cliente if primer_det and primer_det.cliente else pedido.responsableRecepcion or "Consumidor Final"),
            metodo_pago="Efectivo",
            subtotal=subtotal_total,
            iva=0,
            total=subtotal_total,
            monto_recibido=subtotal_total,
            cambio=0,
            pedido=pedido,
        )
        # Crear la facturación para la caja
        Facturacion.objects.create(
            tipo="Venta (Pedido Completado)",
            monto=subtotal_total,
            pedido=pedido,
            fecha=factura.fecha,
            factura=factura,
        )
        return factura


from pathlib import Path
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas
import io


DEFAULT_NEGOCIO_INFO = {
    "nombreComercial": "La Querencia - Restaurante y Café",
    "lema": "Sabores que se sienten como en casa",
    "nit": "900.876.543-1",
    "direccionOrigen": "Cali, Valle del Cauca, Colombia",
    "correo": "contacto@laquerencia.com",
    "telefono": "318 555 1234",
    "web": "www.laquerencia.com",
}


def calcular_desglose_factura(factura: Factura):
    pedido = factura.pedido
    detalles = list(pedido.detalles.select_related("producto").all()) if pedido else []

    items = []
    subtotal_items = 0.0
    for d in detalles:
        line_total = float(d.subtotal or 0)
        precio_unit = float(d.producto.precio) if d.producto else (line_total / d.cantidad if d.cantidad else 0.0)
        items.append({
            "cantidad": int(d.cantidad),
            "descripcion": d.producto.nombre if d.producto else f"Producto #{d.producto_id}",
            "precio_unitario": round(precio_unit, 2),
            "total": round(line_total, 2),
        })
        subtotal_items += line_total

    gastos_envio = float(pedido.costo_envio or 0) if pedido else 0.0
    impuesto = float(factura.iva or 0)
    total_factura = float(factura.total or 0)

    # Asegurar conciliación exacta: Subtotal + Impuesto + Gastos de envío = Total debido
    if abs((subtotal_items + impuesto + gastos_envio) - total_factura) <= 0.05:
        subtotal_mostrar = round(subtotal_items, 2)
        envio_mostrar = round(gastos_envio, 2)
    else:
        subtotal_base = float(factura.subtotal or 0)
        if subtotal_base > 0 and abs((subtotal_base + impuesto) - total_factura) <= 0.05:
            if gastos_envio > 0 and subtotal_base >= gastos_envio and abs((subtotal_base - gastos_envio) - subtotal_items) <= 0.05:
                subtotal_mostrar = round(subtotal_items, 2)
                envio_mostrar = round(gastos_envio, 2)
            else:
                subtotal_mostrar = round(subtotal_base, 2)
                envio_mostrar = 0.0
        else:
            subtotal_mostrar = round(subtotal_items if subtotal_items > 0 else total_factura - impuesto, 2)
            envio_mostrar = round(max(0.0, total_factura - subtotal_mostrar - impuesto), 2)

    return {
        "items": items,
        "subtotal_items": subtotal_mostrar,
        "impuesto": round(impuesto, 2),
        "gastos_envio": envio_mostrar,
        "total": round(total_factura, 2),
    }


def _resolver_ruta_logo() -> Path | None:
    backend_dir = Path(__file__).resolve().parent.parent
    proyecto_root = backend_dir.parent
    candidatos = [
        backend_dir / "core" / "assets" / "logo_morado_recortado.png",
        proyecto_root / "frontend" / "src" / "assets" / "logo_morado_recortado.png",
        proyecto_root / "frontend" / "src" / "assets" / "logo_morado.png",
        proyecto_root / "frontend" / "public" / "logo_morado.png",
        proyecto_root / "frontend" / "src" / "assets" / "logo_morado_silueta.png",
        proyecto_root / "logo_morado_silueta.png",
        proyecto_root / "frontend" / "logo" / "logo.jpeg",
    ]
    for ruta in candidatos:
        if ruta.exists():
            return ruta
    return None


def _truncar_texto(texto: str, fuente: str, tamano: float, ancho_max: float) -> str:
    valor = str(texto or "")
    if stringWidth(valor, fuente, tamano) <= ancho_max:
        return valor
    sufijo = "..."
    while valor and stringWidth(valor + sufijo, fuente, tamano) > ancho_max:
        valor = valor[:-1]
    return (valor + sufijo) if valor else sufijo


def _dibujar_icono_circular(p: canvas.Canvas, cx: float, cy: float, tipo: str, color):
    r = 5.5
    p.saveState()
    p.setStrokeColor(color)
    p.setFillColor(color)
    p.setLineWidth(0.75)
    p.circle(cx, cy, r, stroke=1, fill=0)

    if tipo == "direccion":
        # Casita minimalista
        p.line(cx - 2.6, cy + 0.1, cx, cy + 2.6)
        p.line(cx, cy + 2.6, cx + 2.6, cy + 0.1)
        p.rect(cx - 1.8, cy - 2.3, 3.6, 2.4, stroke=1, fill=0)
    elif tipo == "email":
        p.setFont("Helvetica-Bold", 6.5)
        p.drawCentredString(cx, cy - 2.1, "@")
    elif tipo == "telefono":
        p.setLineWidth(1.0)
        p.arc(cx - 2.4, cy - 2.4, cx + 2.4, cy + 2.4, startAng=210, extent=115)
        p.circle(cx - 1.5, cy + 1.4, 0.7, stroke=0, fill=1)
        p.circle(cx + 1.5, cy - 1.4, 0.7, stroke=0, fill=1)
    elif tipo == "web":
        p.ellipse(cx - 2.2, cy - r + 1.2, cx + 2.2, cy + r - 1.2, stroke=1, fill=0)
        p.line(cx - r + 1.0, cy, cx + r - 1.0, cy)
        p.line(cx, cy - r + 1.0, cx, cy + r - 1.0)
    p.restoreState()


def generar_pdf_factura(factura_id: int, negocio_info: dict | None = None):
    factura = Factura.objects.select_related("pedido").get(idFactura=factura_id)
    pedido = factura.pedido
    desglose = calcular_desglose_factura(factura)
    items = desglose["items"]

    info = {**DEFAULT_NEGOCIO_INFO}
    if negocio_info:
        for clave, valor in negocio_info.items():
            if valor is not None and str(valor).strip():
                info[clave] = str(valor).strip()

    nombre_empresa = info["nombreComercial"]
    nit_empresa = info["nit"]
    lema = info["lema"]
    lema_completo = f"{lema}  •  NIT {nit_empresa}" if nit_empresa and nit_empresa not in lema else lema
    direccion_empresa = info["direccionOrigen"]
    correo_empresa = info["correo"]
    telefono_empresa = info["telefono"]
    web_empresa = info["web"]

    ruta_logo = _resolver_ruta_logo()
    logo_reader = ImageReader(str(ruta_logo)) if ruta_logo else None

    buffer = io.BytesIO()
    p = canvas.Canvas(buffer, pagesize=letter)
    page_w, page_h = letter

    left = 50.0
    right = page_w - 50.0
    table_w = right - left  # 512pt

    dark_line = colors.HexColor("#2f2f2f")
    text_primary = colors.HexColor("#111111")
    text_secondary = colors.HexColor("#595959")
    text_muted = colors.HexColor("#777777")
    meta_border = colors.HexColor("#d6d6d6")
    table_border = colors.HexColor("#7f7f7f")
    header_bg = colors.HexColor("#d9d9d9")
    total_box_border = colors.HexColor("#111111")

    numero_doc = factura.numero_factura or f"FAC-{factura.idFactura:04d}"
    fecha_txt = factura.fecha.strftime("%d/%m/%Y") if factura.fecha else ""
    primer_det = pedido.detalles.first() if pedido else None
    cliente_nombre = (
        factura.razon_social
        or (primer_det.cliente if primer_det and primer_det.cliente else None)
        or (pedido.responsableRecepcion if pedido and pedido.responsableRecepcion else None)
        or "Consumidor Final"
    )
    nit_cliente = (
        factura.nit_cliente
        or (str(primer_det.cedulaCliente) if primer_det and primer_det.cedulaCliente else None)
        or "222222222222"
    )
    destinatario_txt = f"{cliente_nombre}  (NIT / C.C.: {nit_cliente})"

    metodo_pago = factura.metodo_pago or "Efectivo"
    partes_desc = []
    if pedido:
        partes_desc.append(f"Pedido #{pedido.idPedido}")
    partes_desc.append(f"Pago: {metodo_pago}")
    if pedido and pedido.direccionEnvio:
        partes_desc.append(f"Envío: {pedido.direccionEnvio}")
    descripcion_txt = "  •  ".join(partes_desc)

    p.setTitle(f"Factura {numero_doc} - {nombre_empresa}")

    # ==============================================================
    # 1. ENCABEZADO (LOGO + DATOS DE LA EMPRESA + LÍNEA DIVISORIA)
    # ==============================================================
    if logo_reader:
        p.drawImage(
            logo_reader,
            left + 2,
            page_h - 124,
            width=82,
            height=62,
            preserveAspectRatio=True,
            anchor="c",
            mask="auto",
        )
    else:
        p.setFillColor(text_muted)
        p.setFont("Helvetica-Bold", 15)
        p.drawString(left + 4, page_h - 88, "LA QUERENCIA")

    info_x = left + 102
    p.setFillColor(text_secondary)
    p.setFont("Helvetica-Bold", 12)
    p.drawString(info_x, page_h - 68, _truncar_texto(nombre_empresa, "Helvetica-Bold", 12, right - info_x))

    p.setFillColor(text_muted)
    p.setFont("Helvetica", 8.8)
    p.drawString(info_x, page_h - 86, _truncar_texto(lema_completo, "Helvetica", 8.8, right - info_x))

    # Dirección
    _dibujar_icono_circular(p, info_x + 6, page_h - 103, "direccion", text_muted)
    p.setFillColor(text_muted)
    p.setFont("Helvetica", 8.3)
    p.drawString(info_x + 17, page_h - 106, _truncar_texto(direccion_empresa, "Helvetica", 8.3, right - (info_x + 17)))

    # Correo, Teléfono, Web en línea
    y_contacto = page_h - 121
    _dibujar_icono_circular(p, info_x + 6, y_contacto + 3, "email", text_muted)
    p.drawString(info_x + 17, y_contacto, _truncar_texto(correo_empresa, "Helvetica", 8.2, 128))

    tel_x = info_x + 150
    _dibujar_icono_circular(p, tel_x + 6, y_contacto + 3, "telefono", text_muted)
    p.drawString(tel_x + 17, y_contacto, _truncar_texto(telefono_empresa, "Helvetica", 8.2, 102))

    web_x = info_x + 276
    _dibujar_icono_circular(p, web_x + 6, y_contacto + 3, "web", text_muted)
    p.drawString(web_x + 17, y_contacto, _truncar_texto(web_empresa, "Helvetica", 8.2, right - (web_x + 17)))

    # Línea divisoria superior
    y_div_top = page_h - 138
    p.setStrokeColor(dark_line)
    p.setLineWidth(1.2)
    p.line(left, y_div_top, right, y_div_top)

    # ==============================================================
    # 2. TÍTULO CENTRADO: F A C T U R A
    # ==============================================================
    y_titulo = y_div_top - 38
    p.setFillColor(text_primary)
    p.setFont("Helvetica-Bold", 18)
    p.drawCentredString(page_w / 2.0, y_titulo, "F  A  C  T  U  R  A")

    # ==============================================================
    # 3. CUADRO DE METADATOS (3 FILAS)
    # ==============================================================
    meta_top = y_titulo - 18
    meta_row_h = 21.0
    m1 = left + 122.0
    m2 = left + 260.0
    m3 = left + 372.0

    p.setStrokeColor(meta_border)
    p.setLineWidth(0.7)
    # Líneas horizontales
    for i in range(4):
        yy = meta_top - i * meta_row_h
        p.line(left, yy, right, yy)
    # Líneas verticales exteriores y primera división
    p.line(left, meta_top, left, meta_top - 3 * meta_row_h)
    p.line(right, meta_top, right, meta_top - 3 * meta_row_h)
    p.line(m1, meta_top, m1, meta_top - 3 * meta_row_h)
    # Divisiones internas solo en fila 1
    p.line(m2, meta_top, m2, meta_top - meta_row_h)
    p.line(m3, meta_top, m3, meta_top - meta_row_h)

    # Fila 1: Fecha | N.º de factura
    y_r1 = meta_top - 14
    p.setFillColor(text_primary)
    p.setFont("Helvetica", 9)
    p.drawString(left + 6, y_r1, "Fecha de la factura")
    p.setFont("Helvetica-Bold", 9.3)
    p.drawString(m1 + 6, y_r1, fecha_txt)
    p.setFont("Helvetica", 9)
    p.drawString(m2 + 6, y_r1, "N.º de factura")
    p.setFont("Helvetica-Bold", 9.3)
    p.drawString(m3 + 6, y_r1, _truncar_texto(numero_doc, "Helvetica-Bold", 9.3, right - m3 - 10))

    # Fila 2: Destinatario
    y_r2 = meta_top - meta_row_h - 14
    p.setFont("Helvetica", 9)
    p.drawString(left + 6, y_r2, "Destinatario")
    p.drawString(m1 + 6, y_r2, _truncar_texto(destinatario_txt, "Helvetica", 9, right - m1 - 12))

    # Fila 3: Descripción
    y_r3 = meta_top - 2 * meta_row_h - 14
    p.drawString(left + 6, y_r3, "Descripción")
    p.drawString(m1 + 6, y_r3, _truncar_texto(descripcion_txt, "Helvetica", 9, right - m1 - 12))

    # ==============================================================
    # 4. TABLA DE ÍTEMS Y TOTALES INTEGRADOS
    # ==============================================================
    c0 = left
    c1 = left + 78.0   # Cantidad
    c2 = left + 324.0  # Descripción
    c3 = left + 418.0  # Precio unitario
    c4 = right         # Total

    hdr_h = 24.0
    row_h = 22.0
    total_row_h = 24.0

    def dibujar_encabezado_tabla(y_inicio: float) -> float:
        p.saveState()
        p.setFillColor(header_bg)
        p.setStrokeColor(table_border)
        p.setLineWidth(0.85)
        p.rect(c0, y_inicio - hdr_h, table_w, hdr_h, stroke=1, fill=1)
        p.line(c1, y_inicio, c1, y_inicio - hdr_h)
        p.line(c2, y_inicio, c2, y_inicio - hdr_h)
        p.line(c3, y_inicio, c3, y_inicio - hdr_h)

        p.setFillColor(text_primary)
        p.setFont("Helvetica-Bold", 9.3)
        y_txt = y_inicio - 15.5
        p.drawCentredString((c0 + c1) / 2.0, y_txt, "Cantidad")
        p.drawCentredString((c1 + c2) / 2.0, y_txt, "Descripción")
        p.drawCentredString((c2 + c3) / 2.0, y_txt, "Precio unitario")
        p.drawCentredString((c3 + c4) / 2.0, y_txt, "Total")
        p.restoreState()
        return y_inicio - hdr_h

    y_cursor = dibujar_encabezado_tabla(meta_top - 3 * meta_row_h - 18)

    filas_render = list(items)
    filas_minimas = 7
    while len(filas_render) < filas_minimas:
        filas_render.append(None)

    for item in filas_render:
        if y_cursor - row_h < 185:
            p.showPage()
            y_cursor = dibujar_encabezado_tabla(page_h - 60)

        p.setStrokeColor(table_border)
        p.setLineWidth(0.75)
        p.rect(c0, y_cursor - row_h, table_w, row_h, stroke=1, fill=0)
        p.line(c1, y_cursor, c1, y_cursor - row_h)
        p.line(c2, y_cursor, c2, y_cursor - row_h)
        p.line(c3, y_cursor, c3, y_cursor - row_h)

        if item is not None:
            y_txt = y_cursor - 14.5
            p.setFillColor(text_primary)
            p.setFont("Helvetica", 9.2)
            p.drawCentredString((c0 + c1) / 2.0, y_txt, str(item["cantidad"]))
            p.drawString(c1 + 7, y_txt, _truncar_texto(item["descripcion"], "Helvetica", 9.2, (c2 - c1) - 14))
            p.drawRightString(c3 - 7, y_txt, f"${formatear_dinero(item['precio_unitario'])}")
            p.drawRightString(c4 - 7, y_txt, f"${formatear_dinero(item['total'])}")

        y_cursor -= row_h

    # Si no caben las 4 filas de totales + pie en la página actual, saltar de página
    if y_cursor - (3 * row_h + total_row_h) < 115:
        p.showPage()
        y_cursor = page_h - 70

    # Filas de totales (Subtotal, Impuesto, Gastos de envío)
    resumen_filas = [
        ("Subtotal", f"${formatear_dinero(desglose['subtotal_items'])}"),
        ("Impuesto", f"${formatear_dinero(desglose['impuesto'])}"),
        ("Gastos de envío", f"${formatear_dinero(desglose['gastos_envio'])}"),
    ]

    for etiqueta, monto_txt in resumen_filas:
        p.setStrokeColor(table_border)
        p.setLineWidth(0.75)
        p.rect(c0, y_cursor - row_h, table_w, row_h, stroke=1, fill=0)
        p.line(c3, y_cursor, c3, y_cursor - row_h)

        y_txt = y_cursor - 14.5
        p.setFillColor(text_primary)
        p.setFont("Helvetica", 9.5)
        p.drawRightString(c3 - 8, y_txt, etiqueta)
        p.drawRightString(c4 - 7, y_txt, monto_txt)
        y_cursor -= row_h

    # Fila destacada: Total debido
    p.saveState()
    p.setFillColor(header_bg)
    p.setStrokeColor(table_border)
    p.setLineWidth(0.85)
    p.rect(c0, y_cursor - total_row_h, c3 - c0, total_row_h, stroke=1, fill=1)

    p.setFillColor(colors.white)
    p.setStrokeColor(total_box_border)
    p.setLineWidth(1.5)
    p.rect(c3, y_cursor - total_row_h, c4 - c3, total_row_h, stroke=1, fill=1)

    y_total_txt = y_cursor - 15.5
    p.setFillColor(text_primary)
    p.setFont("Helvetica-Bold", 10)
    p.drawRightString(c3 - 8, y_total_txt, "Total debido")
    p.setFont("Helvetica-Bold", 10.3)
    p.drawRightString(c4 - 7, y_total_txt, f"${formatear_dinero(desglose['total'])}")
    p.restoreState()

    y_cursor -= total_row_h

    # Nota discreta de pago si fue efectivo con cambio
    if metodo_pago.lower() == "efectivo" and float(factura.monto_recibido or 0) > 0:
        p.setFillColor(text_muted)
        p.setFont("Helvetica", 8)
        p.drawString(
            left,
            y_cursor - 13,
            f"Pago en Efectivo  •  Recibido: ${formatear_dinero(factura.monto_recibido)}  •  Cambio: ${formatear_dinero(factura.cambio)}",
        )

    # ==============================================================
    # 5. LÍNEA DIVISORIA INFERIOR + AGRADECIMIENTO + LOGO PIE
    # ==============================================================
    y_footer_line = min(y_cursor - 28, 175.0)
    if y_footer_line < 105:
        y_footer_line = max(y_cursor - 24, 92.0)

    p.setStrokeColor(dark_line)
    p.setLineWidth(1.2)
    p.line(left, y_footer_line, right, y_footer_line)

    p.setFillColor(text_primary)
    p.setFont("Helvetica-Bold", 9.8)
    p.drawRightString(right, y_footer_line - 22, "¡Gracias por su confianza!")

    if logo_reader:
        p.drawImage(
            logo_reader,
            right - 68,
            y_footer_line - 82,
            width=64,
            height=48,
            preserveAspectRatio=True,
            anchor="c",
            mask="auto",
        )
    else:
        p.setFillColor(text_muted)
        p.setFont("Helvetica-Bold", 12)
        p.drawRightString(right, y_footer_line - 56, "LA QUERENCIA")

    p.showPage()
    p.save()

    buffer.seek(0)
    return buffer


def formatear_dinero(valor):
    entero, decimales = f"{float(valor):,.2f}".split(".")
    entero = entero.replace(",", ".")
    decimales = decimales.rstrip("0")
    return f"{entero},{decimales}" if decimales else entero
