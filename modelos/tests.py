from datetime import date
from decimal import Decimal
from io import BytesIO
import json

import openpyxl
from django.test import Client, TestCase

from crud.caja import actualizar_pedido_crud, crear_pedido_crud
from crud.inventario import actualizar_producto, crear_plato_con_insumos, formatear_producto
from esquemas.caja import DetallePedidoCreate, PedidoCreate, PedidoUpdate
from esquemas.inventario import InsumoRecetaItem, ProductoCreate, ProductoUpdate
from modelos.models import (
    Categoria,
    Factura,
    Facturacion,
    MovimientoInventario,
    Pedido,
    Producto,
    Reporte,
    Usuario,
)


class PedidoInventarioRecetasTests(TestCase):
    def setUp(self):
        self.categoria = Categoria.objects.create(
            codigo="TEST",
            nombre="Pruebas",
        )
        self.usuario = Usuario.objects.create(
            dni="TEST-USER",
            nombre="Usuario de prueba",
            correo="test-inventario@example.invalid",
            contrasena="solo-prueba",
        )
        self.insumo = Producto.objects.create(
            dni_producto="INSUMO-TEST",
            nombre="Insumo de prueba",
            stock=20,
            es_insumo=True,
            categoria=self.categoria,
        )
        self.plato = crear_plato_con_insumos(
            ProductoCreate(
                dni_producto="PLATO-TEST",
                nombre="Plato de prueba",
                precio=6500,
                stock=0,
                es_insumo=False,
                categoria_id=self.categoria.codigo,
                insumos=[
                    InsumoRecetaItem(
                        producto_id=self.insumo.dni_producto,
                        cantidad=2,
                    )
                ],
            )
        )

    def test_order_consumes_prepared_units_and_cancel_restores_them(self):
        self.insumo.refresh_from_db()
        self.assertEqual(self.insumo.stock, 18)
        self.assertEqual(formatear_producto(self.plato)["stock"], 2)

        pedido = crear_pedido_crud(
            PedidoCreate(
                cliente="Cliente de prueba",
                cedulaCliente=12345678,
                responsableRecepcion="Usuario de prueba",
                detalles=[
                    DetallePedidoCreate(
                        producto_id=self.plato.dni_producto,
                        cantidad=1,
                    )
                ],
            ),
            self.usuario,
        )

        self.insumo.refresh_from_db()
        self.plato.refresh_from_db()
        self.assertEqual(self.insumo.stock, 18)
        self.assertEqual(self.plato.stock, 1)
        self.assertEqual(pedido.detalles.get().subtotal, 6500)
        self.assertEqual(
            pedido.detalles.get().consumos_insumos,
            [{"producto_id": self.plato.dni_producto, "cantidad": 1}],
        )
        self.assertEqual(
            MovimientoInventario.objects.filter(
                pedido__isnull=True,
                producto=self.insumo,
                tipo=MovimientoInventario.Tipo.SALIDA,
                cantidad=2,
            ).count(),
            1,
        )
        self.assertEqual(
            MovimientoInventario.objects.filter(
                pedido=pedido,
                producto=self.plato,
                tipo=MovimientoInventario.Tipo.SALIDA,
                cantidad=1,
            ).count(),
            1,
        )

        otro_insumo = Producto.objects.create(
            dni_producto="INSUMO-OTRO",
            nombre="Otro insumo",
            stock=30,
            es_insumo=True,
            categoria=self.categoria,
        )
        actualizar_producto(
            self.plato.dni_producto,
            ProductoUpdate(
                insumos=[
                    InsumoRecetaItem(
                        producto_id=otro_insumo.dni_producto,
                        cantidad=5,
                    )
                ],
            ),
        )
        self.insumo.refresh_from_db()
        otro_insumo.refresh_from_db()
        self.assertEqual(self.insumo.stock, 18)
        self.assertEqual(otro_insumo.stock, 25)

        actualizar_pedido_crud(pedido.idPedido, PedidoUpdate(estado="Cancelado"))

        self.insumo.refresh_from_db()
        otro_insumo.refresh_from_db()
        self.plato.refresh_from_db()
        self.assertEqual(self.insumo.stock, 18)
        self.assertEqual(otro_insumo.stock, 25)
        self.assertEqual(formatear_producto(self.plato)["stock"], 7)
        self.assertEqual(
            MovimientoInventario.objects.filter(
                pedido=pedido,
                producto=self.plato,
                tipo=MovimientoInventario.Tipo.DEVOLUCION,
                cantidad=1,
            ).count(),
            0,
        )

    def test_saving_updated_recipe_transfers_specified_units(self):
        self.insumo.stock = 10
        self.insumo.save(update_fields=["stock"])
        actualizar_producto(
            self.plato.dni_producto,
            ProductoUpdate(
                insumos=[
                    InsumoRecetaItem(
                        producto_id=self.insumo.dni_producto,
                        cantidad=2,
                    )
                ]
            ),
        )
        self.insumo.refresh_from_db()
        self.plato.refresh_from_db()
        self.assertEqual(self.insumo.stock, 8)
        self.assertEqual(self.plato.stock, 4)
        self.assertEqual(
            MovimientoInventario.objects.filter(
                pedido__isnull=True,
                producto=self.insumo,
                tipo=MovimientoInventario.Tipo.SALIDA,
                cantidad=2,
            ).count(),
            2,
        )


class IntegracionSistemaCompletoTests(TestCase):
    """Pruebas de integración end-to-end para RF-02 a RF-94."""

    def setUp(self):
        self.client = Client()

    def _post_json(self, url, payload, token=None):
        headers = {}
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            **headers,
        )

    def _put_json(self, url, payload, token=None):
        headers = {}
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return self.client.put(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            **headers,
        )

    def _get(self, url, token=None):
        headers = {}
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return self.client.get(url, **headers)

    def _delete(self, url, token=None):
        headers = {}
        if token:
            headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
        return self.client.delete(url, **headers)

    def _crear_admin_y_login(self, dni="1000001", correo="admin.e2e@laquerencia.com"):
        res_reg = self._post_json(
            "/api/auth/register",
            {
                "dni": dni,
                "nombre": "Admin Integracion",
                "correo": correo,
                "contrasena": "PasswordSegura123!",
                "tipo_usuario": "administrador",
                "token": "ADMIN123",
            },
        )
        self.assertEqual(res_reg.status_code, 200, res_reg.content)

        res_login = self._post_json(
            "/api/auth/login",
            {"correo": correo, "contrasena": "PasswordSegura123!"},
        )
        self.assertEqual(res_login.status_code, 200, res_login.content)
        return res_login.json()["access_token"]

    def _crear_factura_en_fecha(
        self,
        usuario,
        numero_factura,
        fecha_factura,
        subtotal,
        iva,
        total,
        metodo_pago="Efectivo",
        eliminado=False,
    ):
        pedido = Pedido.objects.create(
            fecha=fecha_factura,
            estado="Pagado",
            responsableRecepcion="Caja",
            usuario=usuario,
        )
        factura = Factura.objects.create(
            numero_factura=numero_factura,
            nit_cliente="900123456",
            razon_social=f"Cliente {numero_factura}",
            metodo_pago=metodo_pago,
            subtotal=Decimal(str(subtotal)),
            iva=Decimal(str(iva)),
            total=Decimal(str(total)),
            monto_recibido=Decimal(str(total)),
            cambio=Decimal("0.00"),
            pedido=pedido,
            eliminado=eliminado,
        )
        # auto_now_add establece fecha de hoy al crear; actualizamos a la fecha de prueba
        Factura.objects.filter(pk=factura.pk).update(fecha=fecha_factura)
        factura.refresh_from_db()
        return factura

    def test_flujo_completo_acceso_inventario_menu_caja_facturacion_y_reportes(self):
        # 1. ACCESO Y ROLES
        res_sin_token = self._post_json(
            "/api/auth/register",
            {
                "dni": "1000099",
                "nombre": "Intento Admin",
                "correo": "sin.token@laquerencia.com",
                "contrasena": "PasswordSegura123!",
                "tipo_usuario": "administrador",
                "token": "",
            },
        )
        self.assertEqual(res_sin_token.status_code, 400)

        res_normal = self._post_json(
            "/api/auth/register",
            {
                "dni": "2000001",
                "nombre": "Mesero Prueba",
                "correo": "mesero@laquerencia.com",
                "contrasena": "PasswordSegura123!",
                "tipo_usuario": "normal",
            },
        )
        self.assertEqual(res_normal.status_code, 200)
        token_normal = self._post_json(
            "/api/auth/login",
            {"correo": "mesero@laquerencia.com", "contrasena": "PasswordSegura123!"},
        ).json()["access_token"]

        token_admin = self._crear_admin_y_login()

        perfil = self._get("/api/auth/me", token=token_admin)
        self.assertEqual(perfil.status_code, 200)
        self.assertEqual(perfil.json()["tipo_usuario"], "administrador")

        # Control de acceso por rol (usuario normal no accede a endpoints administrativos)
        for url in [
            "/api/facturacion/historial",
            "/api/facturacion/resumen-diario",
            "/api/facturacion/exportar-excel",
            "/api/papelera/",
            "/api/configuracion/metricas",
        ]:
            self.assertEqual(self._get(url, token=token_normal).status_code, 403, url)

        # Generación de token de invitación y registro de segundo admin
        res_inv = self._post_json(
            "/api/auth/generar-token",
            {
                "correo_destino": "admin2@laquerencia.com",
                "tipo_usuario": "administrador",
                "dias_expiracion": 3,
            },
            token=token_admin,
        )
        self.assertEqual(res_inv.status_code, 200)
        token_invitacion = res_inv.json()["token"]

        res_admin2 = self._post_json(
            "/api/auth/register",
            {
                "dni": "1000002",
                "nombre": "Admin Invitado",
                "correo": "admin2@laquerencia.com",
                "contrasena": "PasswordSegura123!",
                "tipo_usuario": "administrador",
                "token": token_invitacion,
            },
        )
        self.assertEqual(res_admin2.status_code, 200)
        self.assertEqual(len(self._get("/api/usuarios/", token=token_admin).json()), 3)

        # 2. INVENTARIO Y PROVEEDORES
        self.assertEqual(
            self._post_json(
                "/api/inventario/categorias",
                {"codigo": "CAT-E2E", "nombre": "Platos Fuertes", "descripcion": "Almuerzos"},
                token=token_admin,
            ).status_code,
            200,
        )
        self.assertEqual(
            self._post_json(
                "/api/inventario/proveedores",
                {
                    "nit": "800111222",
                    "nombre": "Distribuidora Valle",
                    "telefono": "3001234567",
                    "correo": "ventas@valle.com",
                },
                token=token_admin,
            ).status_code,
            200,
        )
        self.assertEqual(
            self._put_json(
                "/api/inventario/proveedores/800111222",
                {
                    "nit": "800111222",
                    "nombre": "Distribuidora Valle SAS",
                    "telefono": "3007654321",
                    "correo": "ventas@valle.com",
                },
                token=token_admin,
            ).status_code,
            200,
        )
        self.assertEqual(
            self._post_json(
                "/api/inventario/productos",
                {
                    "dni_producto": "INS-CARNE",
                    "nombre": "Carne Res",
                    "descripcion": "Porción 200g",
                    "precio": 0,
                    "stock": 10,
                    "es_insumo": True,
                    "categoria_id": "CAT-E2E",
                },
                token=token_admin,
            ).status_code,
            200,
        )
        self.assertEqual(
            self._post_json(
                "/api/inventario/entradas",
                {
                    "cantidad": 15,
                    "precio_compra_unidad": 5000,
                    "proveedor_id": "800111222",
                    "producto_id": "INS-CARNE",
                },
                token=token_admin,
            ).status_code,
            200,
        )
        self.assertEqual(Producto.objects.get(dni_producto="INS-CARNE").stock, 25)

        res_inv_xls = self._get("/api/inventario/reporte/excel", token=token_admin)
        self.assertEqual(res_inv_xls.status_code, 200)
        wb_inv = openpyxl.load_workbook(BytesIO(res_inv_xls.content))
        self.assertIn("Reporte Inventario", wb_inv.sheetnames)

        # 3. MENÚ Y RECETAS
        res_plato = self._post_json(
            "/api/menu/platos",
            {
                "dni_producto": "PLATO-ASADO",
                "nombre": "Carne Asada",
                "descripcion": "Con arroz y ensalada",
                "precio": 15000,
                "stock": 0,
                "es_insumo": False,
                "categoria_id": "CAT-E2E",
                "insumos": [{"producto_id": "INS-CARNE", "cantidad": 5}],
            },
            token=token_admin,
        )
        self.assertEqual(res_plato.status_code, 200, res_plato.content)
        self.assertEqual(res_plato.json()["stock"], 5)
        self.assertEqual(Producto.objects.get(dni_producto="INS-CARNE").stock, 20)

        # 4. GESTIÓN DE CAJA
        res_ped1 = self._post_json(
            "/api/caja/pedidos",
            {
                "cliente": "Laura Gómez",
                "cedulaCliente": 3101234567,
                "responsableRecepcion": "Admin Integracion",
                "direccionEnvio": "Calle 5 # 20-10",
                "distancia_km": 1.0,
                "costo_envio": 4000,
                "detalles": [{"producto_id": "PLATO-ASADO", "cantidad": 2}],
            },
            token=token_admin,
        )
        self.assertEqual(res_ped1.status_code, 200, res_ped1.content)
        ped1_id = res_ped1.json()["idPedido"]
        self.assertEqual(res_ped1.json()["total"], 34000.0)
        self.assertFalse(res_ped1.json()["factura_generada"])
        self.assertEqual(Producto.objects.get(dni_producto="PLATO-ASADO").stock, 3)

        # Segundo pedido que luego se cancela y devuelve stock
        res_ped2 = self._post_json(
            "/api/caja/pedidos",
            {
                "cliente": "Carlos Ruiz",
                "cedulaCliente": 3159876543,
                "responsableRecepcion": "Admin Integracion",
                "detalles": [{"producto_id": "PLATO-ASADO", "cantidad": 1}],
            },
            token=token_admin,
        )
        self.assertEqual(res_ped2.status_code, 200)
        ped2_id = res_ped2.json()["idPedido"]
        self.assertEqual(Producto.objects.get(dni_producto="PLATO-ASADO").stock, 2)

        res_cancel = self._delete(f"/api/caja/pedidos/{ped2_id}", token=token_admin)
        self.assertEqual(res_cancel.status_code, 200)
        self.assertEqual(Producto.objects.get(dni_producto="PLATO-ASADO").stock, 3)

        # Movimientos de inventario reflejan salidas
        movs = self._get("/api/inventario/movimientos", token=token_admin)
        self.assertEqual(movs.status_code, 200)
        self.assertGreaterEqual(len(movs.json()), 2)

        # 5. FACTURACIÓN
        pendientes = self._get("/api/facturacion/pedidos-pendientes", token=token_admin).json()
        ids_pendientes = [p["idPedido"] for p in pendientes]
        self.assertIn(ped1_id, ids_pendientes)
        self.assertNotIn(ped2_id, ids_pendientes)

        # No permitir facturar un pedido cancelado
        res_fac_cancel = self._post_json(
            "/api/facturacion/emitir",
            {
                "pedido_id": ped2_id,
                "numero_factura": "FAC-CANCEL",
                "nit_cliente": "222222222222",
                "razon_social": "Carlos Ruiz",
                "metodo_pago": "Efectivo",
                "iva_porcentaje": 19,
                "monto_recibido": 20000,
            },
            token=token_admin,
        )
        self.assertEqual(res_fac_cancel.status_code, 400)

        sig_num = self._get("/api/facturacion/siguiente-numero", token=token_admin).json()
        self.assertEqual(sig_num["numero_factura"], "FAC-0001")

        # Efectivo insuficiente falla con 400
        res_insuf = self._post_json(
            "/api/facturacion/emitir",
            {
                "pedido_id": ped1_id,
                "numero_factura": "FAC-0001",
                "nit_cliente": "1144000111",
                "razon_social": "Laura Gómez",
                "metodo_pago": "Efectivo",
                "iva_porcentaje": 19,
                "monto_recibido": 10000,
            },
            token=token_admin,
        )
        self.assertEqual(res_insuf.status_code, 400)

        # Emisión válida de factura
        res_fac = self._post_json(
            "/api/facturacion/emitir",
            {
                "pedido_id": ped1_id,
                "numero_factura": "FAC-0001",
                "nit_cliente": "1144000111",
                "razon_social": "Laura Gómez",
                "metodo_pago": "Efectivo",
                "iva_porcentaje": 19,
                "monto_recibido": 50000,
            },
            token=token_admin,
        )
        self.assertEqual(res_fac.status_code, 200, res_fac.content)
        fac_data = res_fac.json()
        self.assertEqual(fac_data["subtotal"], 34000.0)
        self.assertEqual(fac_data["iva"], 6460.0)
        self.assertEqual(fac_data["total"], 40460.0)
        self.assertEqual(fac_data["cambio"], 9540.0)
        self.assertEqual(Pedido.objects.get(idPedido=ped1_id).estado, "Pagado")
        self.assertEqual(Facturacion.objects.filter(factura_id=fac_data["idFactura"]).count(), 1)

        # No se puede cancelar pedido ya facturado
        self.assertEqual(self._delete(f"/api/caja/pedidos/{ped1_id}", token=token_admin).status_code, 409)

        # Descargar PDF de la factura desde Caja
        res_pdf = self._get(f"/api/caja/pedidos/{ped1_id}/pdf", token=token_admin)
        self.assertEqual(res_pdf.status_code, 200)
        self.assertTrue(res_pdf.content.startswith(b"%PDF"))

        # Consultar detalle completo y descargar PDF directo desde Facturación
        res_det = self._get(f"/api/facturacion/historial/{fac_data['idFactura']}", token=token_admin)
        self.assertEqual(res_det.status_code, 200, res_det.content)
        det_json = res_det.json()
        self.assertEqual(det_json["subtotal_items"], 30000.0)
        self.assertEqual(det_json["gastos_envio"], 4000.0)
        self.assertEqual(det_json["iva"], 6460.0)
        self.assertEqual(det_json["total"], 40460.0)
        self.assertEqual(len(det_json["items"]), 1)
        self.assertEqual(det_json["items"][0]["descripcion"], "Carne Asada")

        res_fac_pdf = self._get(
            f"/api/facturacion/historial/{fac_data['idFactura']}/pdf",
            token=token_admin,
        )
        self.assertEqual(res_fac_pdf.status_code, 200)
        self.assertIn("Factura_FAC-0001.pdf", res_fac_pdf["Content-Disposition"])
        self.assertTrue(res_fac_pdf.content.startswith(b"%PDF"))

        # 6. PAPELERA (eliminar y restaurar factura)
        self.assertEqual(
            self._delete(f"/api/facturacion/historial/{fac_data['idFactura']}", token=token_admin).status_code,
            200,
        )
        self.assertEqual(len(self._get("/api/facturacion/historial", token=token_admin).json()), 0)
        papelera = self._get("/api/papelera/", token=token_admin).json()
        self.assertEqual(len(papelera), 1)
        self.assertEqual(papelera[0]["tipo"], "factura")

        self.assertEqual(
            self._post_json(
                "/api/papelera/restaurar",
                {"elementos": [{"tipo": "factura", "id": str(fac_data["idFactura"])}]},
                token=token_admin,
            ).status_code,
            200,
        )
        self.assertEqual(len(self._get("/api/facturacion/historial", token=token_admin).json()), 1)

        # 7. CONFIGURACIÓN Y REPORTES
        metricas = self._get("/api/configuracion/metricas", token=token_admin).json()
        self.assertEqual(metricas["total_ventas"], 40460.0)
        self.assertEqual(metricas["facturas_count"], 1)
        self.assertEqual(metricas["platos_menu"], 1)
        self.assertEqual(metricas["productos_insumos"], 1)

        res_gen = self._get("/api/configuracion/reporte/general-excel", token=token_admin)
        self.assertEqual(res_gen.status_code, 200)
        wb_gen = openpyxl.load_workbook(BytesIO(res_gen.content))
        self.assertEqual(len(wb_gen.sheetnames), 4)

        historial_rep = self._get("/api/configuracion/historial-reportes", token=token_admin).json()
        self.assertGreaterEqual(len(historial_rep), 1)

    def test_rf92_historial_facturas_por_rango_de_fechas(self):
        token_admin = self._crear_admin_y_login(dni="1000010", correo="rf92@laquerencia.com")
        usuario = Usuario.objects.get(dni="1000010")

        self._crear_factura_en_fecha(usuario, "FAC-NOV", date(2026, 11, 28), 10000, 1900, 11900)
        self._crear_factura_en_fecha(usuario, "FAC-DIC-1", date(2026, 12, 5), 20000, 3800, 23800)
        self._crear_factura_en_fecha(usuario, "FAC-DIC-2", date(2026, 12, 12), 30000, 5700, 35700)
        self._crear_factura_en_fecha(
            usuario, "FAC-BORRADA", date(2026, 12, 5), 50000, 9500, 59500, eliminado=True
        )

        # Sin filtro: 3 activas
        todas = self._get("/api/facturacion/historial", token=token_admin)
        self.assertEqual(todas.status_code, 200)
        self.assertEqual([f["numero_factura"] for f in todas.json()], ["FAC-DIC-2", "FAC-DIC-1", "FAC-NOV"])

        # Rango diciembre
        dic = self._get(
            "/api/facturacion/historial?fecha_inicio=2026-12-01&fecha_fin=2026-12-31",
            token=token_admin,
        )
        self.assertEqual(dic.status_code, 200)
        self.assertEqual([f["numero_factura"] for f in dic.json()], ["FAC-DIC-2", "FAC-DIC-1"])

        # Fecha exacta mediante rango
        exacta = self._get(
            "/api/facturacion/historial?fecha_inicio=2026-12-05&fecha_fin=2026-12-05",
            token=token_admin,
        )
        self.assertEqual(exacta.status_code, 200)
        self.assertEqual([f["numero_factura"] for f in exacta.json()], ["FAC-DIC-1"])

        # Solo fecha_inicio y solo fecha_fin
        desde = self._get("/api/facturacion/historial?fecha_inicio=2026-12-10", token=token_admin)
        self.assertEqual([f["numero_factura"] for f in desde.json()], ["FAC-DIC-2"])

        hasta = self._get("/api/facturacion/historial?fecha_fin=2026-11-30", token=token_admin)
        self.assertEqual([f["numero_factura"] for f in hasta.json()], ["FAC-NOV"])

        # Rango inválido (inicio > fin)
        invalido = self._get(
            "/api/facturacion/historial?fecha_inicio=2026-12-20&fecha_fin=2026-12-01",
            token=token_admin,
        )
        self.assertEqual(invalido.status_code, 400)

    def test_rf93_resumen_diario_de_ventas(self):
        token_admin = self._crear_admin_y_login(dni="1000011", correo="rf93@laquerencia.com")
        usuario = Usuario.objects.get(dni="1000011")

        self._crear_factura_en_fecha(usuario, "FAC-1", date(2026, 12, 10), 10000, 1900, 11900, "Efectivo")
        self._crear_factura_en_fecha(usuario, "FAC-2", date(2026, 12, 10), 20000, 3800, 23800, "Tarjeta")
        self._crear_factura_en_fecha(usuario, "FAC-3", date(2026, 12, 12), 50000, 9500, 59500, "Transferencia")
        self._crear_factura_en_fecha(usuario, "FAC-NOV", date(2026, 11, 20), 40000, 7600, 47600, "Efectivo")
        self._crear_factura_en_fecha(
            usuario, "FAC-DEL", date(2026, 12, 10), 99999, 0, 99999, "Efectivo", eliminado=True
        )

        res = self._get(
            "/api/facturacion/resumen-diario?fecha_inicio=2026-12-01&fecha_fin=2026-12-31",
            token=token_admin,
        )
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()

        self.assertEqual(data["total_facturas"], 3)
        self.assertEqual(data["dias_con_ventas"], 2)
        self.assertEqual(data["total_subtotal"], 80000.0)
        self.assertEqual(data["total_iva"], 15200.0)
        self.assertEqual(data["total_ventas"], 95200.0)
        self.assertEqual(data["promedio_diario"], 47600.0)
        self.assertAlmostEqual(data["ticket_promedio"], 31733.33, places=2)
        self.assertEqual(data["mejor_dia"]["fecha"], "2026-12-12")
        self.assertEqual(data["mejor_dia"]["total"], 59500.0)

        # Días ordenados del más reciente al más antiguo
        self.assertEqual([d["fecha"] for d in data["dias"]], ["2026-12-12", "2026-12-10"])
        dia_10 = data["dias"][1]
        self.assertEqual(dia_10["cantidad_facturas"], 2)
        self.assertEqual(dia_10["total"], 35700.0)
        self.assertEqual(len(dia_10["por_metodo_pago"]), 2)

        # Rango inválido
        self.assertEqual(
            self._get(
                "/api/facturacion/resumen-diario?fecha_inicio=2026-12-15&fecha_fin=2026-12-01",
                token=token_admin,
            ).status_code,
            400,
        )

    def test_rf94_reporte_mensual_facturacion_excel(self):
        token_admin = self._crear_admin_y_login(dni="1000012", correo="rf94@laquerencia.com")
        usuario = Usuario.objects.get(dni="1000012")

        self._crear_factura_en_fecha(usuario, "FAC-NOV-1", date(2026, 11, 15), 10000, 1900, 11900, "Efectivo")
        self._crear_factura_en_fecha(usuario, "FAC-DIC-A", date(2026, 12, 3), 25000, 4750, 29750, "Tarjeta")
        self._crear_factura_en_fecha(usuario, "FAC-DIC-B", date(2026, 12, 14), 15000, 2850, 17850, "Efectivo")
        self._crear_factura_en_fecha(
            usuario, "FAC-DIC-DEL", date(2026, 12, 14), 80000, 15200, 95200, "Efectivo", eliminado=True
        )

        res = self._get("/api/facturacion/exportar-excel?mes=2026-12", token=token_admin)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertIn("Reporte_Facturacion_Mensual_2026-12.xlsx", res["Content-Disposition"])

        wb = openpyxl.load_workbook(BytesIO(res.content))
        self.assertEqual(wb.sheetnames, ["Resumen Mensual", "Resumen Diario", "Detalle Facturas"])

        ws_detalle = wb["Detalle Facturas"]
        filas_detalle = list(ws_detalle.iter_rows(values_only=True))
        # Encabezado + 2 facturas activas de diciembre + fila TOTALES
        self.assertEqual(len(filas_detalle), 4)
        self.assertEqual(filas_detalle[1][0], "FAC-DIC-A")
        self.assertEqual(filas_detalle[2][0], "FAC-DIC-B")
        self.assertEqual(filas_detalle[3][0], "TOTALES")
        self.assertEqual(filas_detalle[3][8], 47600.0)

        ws_diario = wb["Resumen Diario"]
        filas_diario = list(ws_diario.iter_rows(values_only=True))
        # Encabezado + 2 días + fila TOTAL
        self.assertEqual(len(filas_diario), 4)
        self.assertEqual(filas_diario[3][0], "TOTAL")
        self.assertEqual(filas_diario[3][4], 47600.0)

        # Registro de auditoría en Reporte
        self.assertTrue(Reporte.objects.filter(tipo__icontains="2026-12").exists())

        # Validaciones de errores
        self.assertEqual(
            self._get("/api/facturacion/exportar-excel?mes=2026-99", token=token_admin).status_code,
            400,
        )
        self.assertEqual(
            self._get(
                "/api/facturacion/exportar-excel?fecha_inicio=2026-12-20&fecha_fin=2026-12-01",
                token=token_admin,
            ).status_code,
            400,
        )

