import calendar
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from typing import Optional

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from ninja import Router
from ninja.errors import HttpError

from crud.caja import calcular_desglose_factura, generar_pdf_factura
from esquemas.facturacion import (
    FacturaDetalleResponse,
    FacturaEmitirRequest,
    FacturaResponse,
    PedidoPendienteResponse,
    ResumenDiarioVentasResponse,
)
from modelos.models import Factura, Facturacion, Pedido, Reporte
from rutas.auth import AuthBearer

facturacion_router = Router()

MESES_ES = {
    1: "Enero",
    2: "Febrero",
    3: "Marzo",
    4: "Abril",
    5: "Mayo",
    6: "Junio",
    7: "Julio",
    8: "Agosto",
    9: "Septiembre",
    10: "Octubre",
    11: "Noviembre",
    12: "Diciembre",
}


def verificar_admin(request):
    if request.auth.tipo_usuario != "administrador":
        raise HttpError(403, "Se requieren permisos de administrador.")


def validar_rango_fechas(fecha_inicio: Optional[date], fecha_fin: Optional[date]):
    if fecha_inicio and fecha_fin and fecha_inicio > fecha_fin:
        raise HttpError(400, "La fecha inicial no puede ser mayor que la fecha final.")


def parsear_mes_periodo(mes: str) -> tuple[date, date, str]:
    valor = mes.strip()
    partes = valor.split("-")
    if len(partes) != 2 or len(partes[0]) != 4 or len(partes[1]) != 2:
        raise HttpError(400, "El parámetro 'mes' debe tener formato YYYY-MM (ejemplo: 2026-12).")
    try:
        anio = int(partes[0])
        numero_mes = int(partes[1])
        ultimo_dia = calendar.monthrange(anio, numero_mes)[1]
    except (ValueError, calendar.IllegalMonthError):
        raise HttpError(400, "El parámetro 'mes' no corresponde a un mes válido (YYYY-MM).")
    inicio = date(anio, numero_mes, 1)
    fin = date(anio, numero_mes, ultimo_dia)
    etiqueta = f"{MESES_ES[numero_mes]} {anio} ({valor})"
    return inicio, fin, etiqueta


def filtrar_facturas_queryset(
    fecha_inicio: Optional[date] = None,
    fecha_fin: Optional[date] = None,
):
    validar_rango_fechas(fecha_inicio, fecha_fin)
    qs = Factura.objects.filter(eliminado=False).select_related("pedido")
    if fecha_inicio:
        qs = qs.filter(fecha__gte=fecha_inicio)
    if fecha_fin:
        qs = qs.filter(fecha__lte=fecha_fin)
    return qs


def construir_resumen_diario(
    facturas,
    fecha_inicio: Optional[date] = None,
    fecha_fin: Optional[date] = None,
) -> dict:
    por_dia = defaultdict(lambda: {
        "cantidad_facturas": 0,
        "subtotal": Decimal("0.00"),
        "iva": Decimal("0.00"),
        "total": Decimal("0.00"),
        "metodos": defaultdict(lambda: {"cantidad_facturas": 0, "total": Decimal("0.00")}),
    })
    metodos_globales = defaultdict(lambda: {"cantidad_facturas": 0, "total": Decimal("0.00")})

    total_subtotal = Decimal("0.00")
    total_iva = Decimal("0.00")
    total_ventas = Decimal("0.00")
    total_facturas = 0

    for f in facturas:
        if not f.fecha:
            continue
        subtotal = Decimal(f.subtotal or 0)
        iva = Decimal(f.iva or 0)
        total = Decimal(f.total or 0)
        metodo = (f.metodo_pago or "Sin especificar").strip() or "Sin especificar"

        dia = por_dia[f.fecha]
        dia["cantidad_facturas"] += 1
        dia["subtotal"] += subtotal
        dia["iva"] += iva
        dia["total"] += total
        dia["metodos"][metodo]["cantidad_facturas"] += 1
        dia["metodos"][metodo]["total"] += total

        metodos_globales[metodo]["cantidad_facturas"] += 1
        metodos_globales[metodo]["total"] += total

        total_subtotal += subtotal
        total_iva += iva
        total_ventas += total
        total_facturas += 1

    dias = []
    for fecha_dia in sorted(por_dia.keys(), reverse=True):
        info = por_dia[fecha_dia]
        total_dia = float(info["total"])
        cant_dia = info["cantidad_facturas"]
        metodos_dia = []
        for nombre_metodo, datos_metodo in sorted(
            info["metodos"].items(), key=lambda item: item[1]["total"], reverse=True
        ):
            monto_metodo = float(datos_metodo["total"])
            porcentaje = round((monto_metodo / total_dia) * 100, 2) if total_dia > 0 else 0.0
            metodos_dia.append({
                "metodo_pago": nombre_metodo,
                "cantidad_facturas": datos_metodo["cantidad_facturas"],
                "total": round(monto_metodo, 2),
                "porcentaje": porcentaje,
            })

        dias.append({
            "fecha": fecha_dia,
            "cantidad_facturas": cant_dia,
            "subtotal": round(float(info["subtotal"]), 2),
            "iva": round(float(info["iva"]), 2),
            "total": round(total_dia, 2),
            "ticket_promedio": round(total_dia / cant_dia, 2) if cant_dia > 0 else 0.0,
            "por_metodo_pago": metodos_dia,
        })

    total_ventas_float = float(total_ventas)
    por_metodo_pago = []
    for nombre_metodo, datos_metodo in sorted(
        metodos_globales.items(), key=lambda item: item[1]["total"], reverse=True
    ):
        monto_metodo = float(datos_metodo["total"])
        porcentaje = round((monto_metodo / total_ventas_float) * 100, 2) if total_ventas_float > 0 else 0.0
        por_metodo_pago.append({
            "metodo_pago": nombre_metodo,
            "cantidad_facturas": datos_metodo["cantidad_facturas"],
            "total": round(monto_metodo, 2),
            "porcentaje": porcentaje,
        })

    dias_con_ventas = len(dias)
    mejor_dia = max(dias, key=lambda d: (d["total"], d["fecha"])) if dias else None

    return {
        "fecha_inicio": fecha_inicio,
        "fecha_fin": fecha_fin,
        "total_ventas": round(total_ventas_float, 2),
        "total_subtotal": round(float(total_subtotal), 2),
        "total_iva": round(float(total_iva), 2),
        "total_facturas": total_facturas,
        "dias_con_ventas": dias_con_ventas,
        "promedio_diario": round(total_ventas_float / dias_con_ventas, 2) if dias_con_ventas > 0 else 0.0,
        "ticket_promedio": round(total_ventas_float / total_facturas, 2) if total_facturas > 0 else 0.0,
        "mejor_dia": mejor_dia,
        "por_metodo_pago": por_metodo_pago,
        "dias": dias,
    }


def siguiente_numero_factura():
    consecutivo = Factura.objects.count() + 1
    numero_factura = f"FAC-{consecutivo:04d}"
    while Factura.objects.filter(numero_factura=numero_factura).exists():
        consecutivo += 1
        numero_factura = f"FAC-{consecutivo:04d}"
    return numero_factura


@facturacion_router.get("/siguiente-numero", auth=AuthBearer())
def obtener_siguiente_numero_factura(request):
    verificar_admin(request)
    return {"numero_factura": siguiente_numero_factura()}


@facturacion_router.get("/pedidos-pendientes", response=list[PedidoPendienteResponse], auth=AuthBearer())
def listar_pedidos_pendientes(request):
    verificar_admin(request)
    pedidos_sin_factura = (
        Pedido.objects.filter(facturas__isnull=True)
        .exclude(estado="Cancelado")
        .order_by("-fecha", "-idPedido")
    )

    resp = []
    for p in pedidos_sin_factura:
        total = sum([d.subtotal for d in p.detalles.all()])
        detalle = p.detalles.first()
        cliente_nombre = (
            detalle.cliente if detalle and detalle.cliente
            else p.responsableRecepcion or "Sin Nombre"
        )

        resp.append({
            "idPedido": p.idPedido,
            "fecha": p.fecha,
            "cliente": cliente_nombre,
            "estado": p.estado,
            "total": float(total + p.costo_envio),
        })
    return resp


def formatear_factura_detallada(factura: Factura) -> dict:
    desglose = calcular_desglose_factura(factura)
    pedido = factura.pedido
    return {
        "idFactura": factura.idFactura,
        "numero_factura": factura.numero_factura or f"ID-{factura.idFactura}",
        "fecha": factura.fecha,
        "nit_cliente": factura.nit_cliente or "N/A",
        "razon_social": factura.razon_social or "N/A",
        "metodo_pago": factura.metodo_pago or "N/A",
        "subtotal": float(factura.subtotal),
        "iva": float(factura.iva),
        "total": float(factura.total),
        "monto_recibido": float(factura.monto_recibido),
        "cambio": float(factura.cambio),
        "pedido_id": pedido.idPedido if pedido else 0,
        "gastos_envio": desglose["gastos_envio"],
        "subtotal_items": desglose["subtotal_items"],
        "direccion_envio": pedido.direccionEnvio if pedido else None,
        "responsable_recepcion": pedido.responsableRecepcion if pedido else None,
        "items": desglose["items"],
    }


@facturacion_router.post("/emitir", response=FacturaDetalleResponse, auth=AuthBearer())
def emitir_factura(request, datos: FacturaEmitirRequest):
    verificar_admin(request)
    if datos.iva_porcentaje < 0 or datos.iva_porcentaje > 100:
        raise HttpError(400, "El porcentaje de IVA debe estar entre 0 y 100.")

    with transaction.atomic():
        try:
            pedido = Pedido.objects.select_for_update().get(idPedido=datos.pedido_id)
        except Pedido.DoesNotExist:
            raise HttpError(404, "Pedido no encontrado")

        if pedido.estado == "Cancelado":
            raise HttpError(400, "No se puede facturar un pedido cancelado.")

        if Factura.objects.filter(pedido=pedido).exists():
            raise HttpError(400, "Este pedido ya ha sido facturado")

        subtotal = sum((Decimal(d.subtotal) for d in pedido.detalles.all()), Decimal("0.00")) + Decimal(
            pedido.costo_envio or 0
        )
        iva_pct = Decimal(str(datos.iva_porcentaje))
        iva_calculado = ((subtotal * iva_pct) / Decimal("100")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        total_pagar = (subtotal + iva_calculado).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

        monto_rec_dec = Decimal(str(datos.monto_recibido or 0)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        cambio_dec = Decimal("0.00")
        if datos.metodo_pago.lower() == "efectivo":
            if monto_rec_dec < total_pagar:
                raise HttpError(400, "El monto recibido es menor al total a pagar.")
            cambio_dec = (monto_rec_dec - total_pagar).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        else:
            monto_rec_dec = total_pagar  # Tarjeta o Transferencia exacta

        num_factura = (datos.numero_factura or "").strip() or siguiente_numero_factura()
        if len(num_factura) > 50:
            raise HttpError(400, "El número de factura no puede superar 50 caracteres.")
        if Factura.objects.filter(numero_factura=num_factura).exists():
            raise HttpError(409, "Ese número de factura ya está registrado. Elige otro número.")

        factura = Factura.objects.create(
            numero_factura=num_factura,
            nit_cliente=datos.nit_cliente,
            razon_social=datos.razon_social,
            metodo_pago=datos.metodo_pago,
            subtotal=subtotal,
            iva=iva_calculado,
            total=total_pagar,
            monto_recibido=monto_rec_dec,
            cambio=cambio_dec,
            pedido=pedido,
        )

        Facturacion.objects.create(
            tipo=f"Venta ({datos.metodo_pago})",
            monto=total_pagar,
            pedido=pedido,
            fecha=factura.fecha,
            factura=factura,
        )

        pedido.estado = "Pagado"
        pedido.save(update_fields=["estado"])

        return formatear_factura_detallada(factura)


@facturacion_router.get("/historial", response=list[FacturaResponse], auth=AuthBearer())
def historial_facturas(
    request,
    fecha_inicio: Optional[date] = None,
    fecha_fin: Optional[date] = None,
):
    verificar_admin(request)
    facturas = filtrar_facturas_queryset(fecha_inicio, fecha_fin).order_by("-fecha", "-idFactura")
    resp = []
    for f in facturas:
        resp.append({
            "idFactura": f.idFactura,
            "numero_factura": f.numero_factura or f"ID-{f.idFactura}",
            "fecha": f.fecha,
            "nit_cliente": f.nit_cliente or "N/A",
            "razon_social": f.razon_social or "N/A",
            "metodo_pago": f.metodo_pago or "N/A",
            "subtotal": float(f.subtotal),
            "iva": float(f.iva),
            "total": float(f.total),
            "monto_recibido": float(f.monto_recibido),
            "cambio": float(f.cambio),
            "pedido_id": f.pedido.idPedido if f.pedido else 0,
        })
    return resp


@facturacion_router.get("/resumen-diario", response=ResumenDiarioVentasResponse, auth=AuthBearer())
def resumen_diario_ventas(
    request,
    fecha_inicio: Optional[date] = None,
    fecha_fin: Optional[date] = None,
):
    verificar_admin(request)
    facturas = list(filtrar_facturas_queryset(fecha_inicio, fecha_fin).order_by("-fecha", "-idFactura"))
    return construir_resumen_diario(facturas, fecha_inicio=fecha_inicio, fecha_fin=fecha_fin)


@facturacion_router.get("/historial/{id}", response=FacturaDetalleResponse, auth=AuthBearer())
def obtener_factura_detalle(request, id: int):
    verificar_admin(request)
    try:
        factura = Factura.objects.select_related("pedido").get(idFactura=id, eliminado=False)
        return formatear_factura_detallada(factura)
    except Factura.DoesNotExist:
        raise HttpError(404, "Factura no encontrada")


@facturacion_router.get("/historial/{id}/pdf", auth=AuthBearer())
def descargar_pdf_factura(
    request,
    id: int,
    empresa: Optional[str] = None,
    lema: Optional[str] = None,
    nit_empresa: Optional[str] = None,
    direccion_empresa: Optional[str] = None,
    correo_empresa: Optional[str] = None,
    telefono_empresa: Optional[str] = None,
    web_empresa: Optional[str] = None,
):
    verificar_admin(request)
    try:
        factura = Factura.objects.select_related("pedido").get(idFactura=id, eliminado=False)
    except Factura.DoesNotExist:
        raise HttpError(404, "Factura no encontrada")

    negocio_info = {
        "nombreComercial": empresa,
        "lema": lema,
        "nit": nit_empresa,
        "direccionOrigen": direccion_empresa,
        "correo": correo_empresa,
        "telefono": telefono_empresa,
        "web": web_empresa,
    }
    buffer = generar_pdf_factura(factura.idFactura, negocio_info=negocio_info)
    codigo_archivo = (factura.numero_factura or f"ID-{factura.idFactura}").replace(" ", "_")
    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="Factura_{codigo_archivo}.pdf"'
    return response


@facturacion_router.delete("/historial/{id}", auth=AuthBearer())
def eliminar_factura(request, id: int):
    verificar_admin(request)
    try:
        factura = Factura.objects.get(idFactura=id, eliminado=False)
        factura.eliminado = True
        factura.save(update_fields=["eliminado"])
        return {"success": True}
    except Factura.DoesNotExist:
        raise HttpError(404, "Factura no encontrada")


@facturacion_router.get("/exportar-excel", auth=AuthBearer())
def exportar_facturas_excel(
    request,
    mes: Optional[str] = None,
    fecha_inicio: Optional[date] = None,
    fecha_fin: Optional[date] = None,
):
    verificar_admin(request)

    if mes:
        inicio_filtro, fin_filtro, etiqueta_periodo = parsear_mes_periodo(mes)
        nombre_archivo = f"Reporte_Facturacion_Mensual_{mes.strip()}.xlsx"
        tipo_reporte = f"Reporte Mensual de Facturación ({mes.strip()}) (Excel)"
    elif fecha_inicio or fecha_fin:
        validar_rango_fechas(fecha_inicio, fecha_fin)
        inicio_filtro, fin_filtro = fecha_inicio, fecha_fin
        desde_txt = fecha_inicio.isoformat() if fecha_inicio else "inicio"
        hasta_txt = fecha_fin.isoformat() if fecha_fin else "hoy"
        etiqueta_periodo = f"{desde_txt} a {hasta_txt}"
        nombre_archivo = f"Reporte_Facturacion_{desde_txt}_a_{hasta_txt}.xlsx"
        tipo_reporte = f"Reporte de Facturación ({etiqueta_periodo}) (Excel)"
    else:
        inicio_filtro, fin_filtro = None, None
        etiqueta_periodo = "Histórico completo"
        nombre_archivo = "Reporte_Ventas_Mensual.xlsx"
        tipo_reporte = "Reporte Mensual de Facturación (Excel)"

    facturas = list(
        filtrar_facturas_queryset(inicio_filtro, fin_filtro).order_by("fecha", "idFactura")
    )
    resumen = construir_resumen_diario(facturas, fecha_inicio=inicio_filtro, fecha_fin=fin_filtro)

    nombre_usuario = getattr(request.auth, "nombre", "Administrador")
    Reporte.objects.create(
        fechaGeneracion=timezone.now().date(),
        tipo=tipo_reporte,
        GeneradoPor=nombre_usuario,
    )

    wb = openpyxl.Workbook()
    header_fill = PatternFill(start_color="5240CF", end_color="5240CF", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    title_font = Font(bold=True, size=14, color="1E293B")
    total_fill = PatternFill(start_color="EEF2FF", end_color="EEF2FF", fill_type="solid")
    total_font = Font(bold=True, size=11, color="1E293B")
    currency_fmt = "$#,##0.00"

    # ------------------ HOJA 1: RESUMEN MENSUAL ------------------
    ws_resumen = wb.active
    ws_resumen.title = "Resumen Mensual"
    ws_resumen.append(["REPORTE MENSUAL DE FACTURACIÓN - LA QUERENCIA"])
    ws_resumen["A1"].font = title_font
    ws_resumen.append([f"Periodo: {etiqueta_periodo}"])
    ws_resumen.append([f"Generado el: {timezone.now().strftime('%Y-%m-%d %H:%M:%S')}"])
    ws_resumen.append([f"Generado por: {nombre_usuario}"])
    ws_resumen.append([])

    ws_resumen.append(["Indicador", "Valor"])
    for cell in ws_resumen[6]:
        cell.fill = header_fill
        cell.font = header_font

    kpis = [
        ("Total Facturas Emitidas", resumen["total_facturas"], False),
        ("Días con Ventas", resumen["dias_con_ventas"], False),
        ("Subtotal Acumulado ($)", resumen["total_subtotal"], True),
        ("IVA Acumulado ($)", resumen["total_iva"], True),
        ("Total Ventas Facturadas ($)", resumen["total_ventas"], True),
        ("Promedio Diario de Ventas ($)", resumen["promedio_diario"], True),
        ("Ticket Promedio por Factura ($)", resumen["ticket_promedio"], True),
    ]
    for etiqueta, valor, es_moneda in kpis:
        ws_resumen.append([etiqueta, valor])
        if es_moneda:
            ws_resumen.cell(row=ws_resumen.max_row, column=2).number_format = currency_fmt

    ws_resumen.append([])
    ws_resumen.append(["Desglose por Método de Pago", "Facturas", "Total ($)", "Participación (%)"])
    fila_hdr_metodos = ws_resumen.max_row
    for cell in ws_resumen[fila_hdr_metodos]:
        cell.fill = header_fill
        cell.font = header_font

    for m in resumen["por_metodo_pago"]:
        ws_resumen.append([m["metodo_pago"], m["cantidad_facturas"], m["total"], m["porcentaje"] / 100.0])
        ws_resumen.cell(row=ws_resumen.max_row, column=3).number_format = currency_fmt
        ws_resumen.cell(row=ws_resumen.max_row, column=4).number_format = "0.00%"

    # ------------------ HOJA 2: RESUMEN DIARIO ------------------
    ws_diario = wb.create_sheet(title="Resumen Diario")
    ws_diario.append(["Fecha", "Facturas", "Subtotal", "IVA", "Total Ventas", "Ticket Promedio"])
    for cell in ws_diario[1]:
        cell.fill = header_fill
        cell.font = header_font

    for dia in sorted(resumen["dias"], key=lambda d: d["fecha"]):
        ws_diario.append([
            dia["fecha"].strftime("%Y-%m-%d"),
            dia["cantidad_facturas"],
            dia["subtotal"],
            dia["iva"],
            dia["total"],
            dia["ticket_promedio"],
        ])
        for col_idx in (3, 4, 5, 6):
            ws_diario.cell(row=ws_diario.max_row, column=col_idx).number_format = currency_fmt

    ws_diario.append([
        "TOTAL",
        resumen["total_facturas"],
        resumen["total_subtotal"],
        resumen["total_iva"],
        resumen["total_ventas"],
        resumen["ticket_promedio"],
    ])
    for cell in ws_diario[ws_diario.max_row]:
        cell.fill = total_fill
        cell.font = total_font
    for col_idx in (3, 4, 5, 6):
        ws_diario.cell(row=ws_diario.max_row, column=col_idx).number_format = currency_fmt

    # ------------------ HOJA 3: DETALLE FACTURAS ------------------
    ws_detalle = wb.create_sheet(title="Detalle Facturas")
    headers = [
        "Consecutivo",
        "Fecha",
        "# Pedido",
        "NIT",
        "Razón Social",
        "Método Pago",
        "Subtotal",
        "IVA",
        "Total",
        "Monto Recibido",
        "Cambio",
    ]
    ws_detalle.append(headers)
    for cell in ws_detalle[1]:
        cell.fill = header_fill
        cell.font = header_font

    for f in facturas:
        ws_detalle.append([
            f.numero_factura or f"ID-{f.idFactura}",
            f.fecha.strftime("%Y-%m-%d") if f.fecha else "",
            f.pedido.idPedido if f.pedido else 0,
            f.nit_cliente or "N/A",
            f.razon_social or "N/A",
            f.metodo_pago or "N/A",
            float(f.subtotal),
            float(f.iva),
            float(f.total),
            float(f.monto_recibido),
            float(f.cambio),
        ])
        for col_idx in (7, 8, 9, 10, 11):
            ws_detalle.cell(row=ws_detalle.max_row, column=col_idx).number_format = currency_fmt

    ws_detalle.append([
        "TOTALES",
        "",
        "",
        "",
        f"{resumen['total_facturas']} factura(s)",
        "",
        resumen["total_subtotal"],
        resumen["total_iva"],
        resumen["total_ventas"],
        "",
        "",
    ])
    for cell in ws_detalle[ws_detalle.max_row]:
        cell.fill = total_fill
        cell.font = total_font
    for col_idx in (7, 8, 9):
        ws_detalle.cell(row=ws_detalle.max_row, column=col_idx).number_format = currency_fmt

    # Auto-ajustar anchos de columnas
    for ws in wb.worksheets:
        for col in ws.columns:
            max_len = max((len(str(cell.value or "")) for cell in col), default=10)
            col_letter = get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 45)
            for cell in col:
                if cell.row == 1 and ws != ws_resumen:
                    cell.alignment = Alignment(horizontal="center")

    stream = BytesIO()
    wb.save(stream)
    stream.seek(0)

    response = HttpResponse(
        stream.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{nombre_archivo}"'
    return response
