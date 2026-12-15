from ninja import Schema
from typing import List, Optional
from datetime import date

class FacturaEmitirRequest(Schema):
    pedido_id: int
    numero_factura: Optional[str] = None
    nit_cliente: str
    razon_social: str
    metodo_pago: str
    iva_porcentaje: float
    monto_recibido: Optional[float] = 0

class FacturaResponse(Schema):
    idFactura: int
    numero_factura: str
    fecha: date
    nit_cliente: str
    razon_social: str
    metodo_pago: str
    subtotal: float
    iva: float
    total: float
    monto_recibido: float
    cambio: float
    pedido_id: int


class FacturaDetalleItem(Schema):
    cantidad: int
    descripcion: str
    precio_unitario: float
    total: float


class FacturaDetalleResponse(FacturaResponse):
    gastos_envio: float
    subtotal_items: float
    direccion_envio: Optional[str] = None
    responsable_recepcion: Optional[str] = None
    items: List[FacturaDetalleItem]
    
class PedidoPendienteResponse(Schema):
    idPedido: int
    fecha: date
    cliente: str
    celular_cliente: Optional[str] = None
    estado: str
    total: float


class MetodoPagoResumen(Schema):
    metodo_pago: str
    cantidad_facturas: int
    total: float
    porcentaje: float


class VentaDiariaItem(Schema):
    fecha: date
    cantidad_facturas: int
    subtotal: float
    iva: float
    total: float
    ticket_promedio: float
    por_metodo_pago: List[MetodoPagoResumen]


class ResumenDiarioVentasResponse(Schema):
    fecha_inicio: Optional[date] = None
    fecha_fin: Optional[date] = None
    total_ventas: float
    total_subtotal: float
    total_iva: float
    total_facturas: int
    dias_con_ventas: int
    promedio_diario: float
    ticket_promedio: float
    mejor_dia: Optional[VentaDiariaItem] = None
    por_metodo_pago: List[MetodoPagoResumen]
    dias: List[VentaDiariaItem]

