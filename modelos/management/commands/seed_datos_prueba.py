from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.apps import apps
from django.contrib.auth.hashers import make_password
from django.core.management.base import BaseCommand
from django.core.management.color import no_style
from django.db import connection, transaction

from modelos.models import (
    Administrador,
    Categoria,
    DetallePedido,
    EntradaProducto,
    Factura,
    Facturacion,
    MovimientoInventario,
    Pedido,
    Producto,
    Proveedor,
    RecetaInsumo,
    Usuario,
)


class Command(BaseCommand):
    help = "Carga datos realistas de prueba (30 pedidos, facturas multi-fecha, inventario y menú) de forma idempotente."

    def _sincronizar_secuencias(self):
        modelos_app = list(apps.get_app_config("modelos").get_models())
        sentencias = connection.ops.sequence_reset_sql(no_style(), modelos_app)
        if sentencias:
            with connection.cursor() as cursor:
                for sql in sentencias:
                    cursor.execute(sql)

    def handle(self, *args, **options):
        with transaction.atomic():
            self._sincronizar_secuencias()
            usuario = (
                Usuario.objects.filter(tipo_usuario="administrador").first()
                or Usuario.objects.first()
            )
            if usuario is None:
                usuario = Usuario.objects.create(
                    dni="9999999999",
                    nombre="Administrador Demo",
                    correo="admin.demo@laquerencia.com",
                    contrasena=make_password("Admin1234!"),
                    tipo_usuario="administrador",
                )
                Administrador.objects.get_or_create(usuario=usuario)

            # 1. Categorías
            categorias_data = [
                ("CAT-PLATO", "Platos Fuertes", "Almuerzos, carnes y platos principales de la casa"),
                ("CAT-DESAY", "Desayunos y Panadería", "Desayunos tradicionales, sándwiches y horneados"),
                ("CAT-BEBID", "Bebidas Frías y Café", "Cafés especiales, limonadas y jugos naturales"),
                ("CAT-POSTR", "Postres y Repostería", "Tortas, brownies y acompañamientos dulces"),
                ("CAT-INSUM", "Insumos de Cocina", "Materias primas y abastecimiento general"),
            ]
            categorias = {}
            cat_creadas = 0
            for codigo, nombre, desc in categorias_data:
                cat, created = Categoria.objects.get_or_create(
                    codigo=codigo,
                    defaults={"nombre": nombre, "descripcion": desc},
                )
                categorias[codigo] = cat
                if created:
                    cat_creadas += 1

            # 2. Proveedores
            proveedores_data = [
                ("900100201", "Cafetal del Valle S.A.S.", "3184501122", "ventas@cafetaldelvalle.com"),
                ("900100202", "Lácteos y Derivados del Sur", "3157803344", "pedidos@lacteosdelsur.com"),
                ("900100203", "Carnes Selectas La Hacienda", "3106205566", "contacto@carneslahacienda.com"),
                ("900100204", "Frutas y Verduras La Galería", "3128907788", "comercial@frutaslagaleria.com"),
                ("900100205", "Panadería Artesanal El Horno", "3173409900", "pedidos@elhornoartesanal.com"),
            ]
            proveedores = {}
            prov_creados = 0
            for nit, nombre, tel, correo in proveedores_data:
                prov, created = Proveedor.objects.get_or_create(
                    nit=nit,
                    defaults={"nombre": nombre, "telefono": tel, "correo": correo, "eliminado": False},
                )
                proveedores[nit] = prov
                if created:
                    prov_creados += 1

            # 3. Insumos de inventario
            insumos_data = [
                ("INS-CAFE-ESP", "Café Especial Molido 500g", "Tueste medio origen Valle del Cauca", 28, "CAT-INSUM"),
                ("INS-LECHE", "Leche Entera x 1L", "Leche fresca pasteurizada", 42, "CAT-INSUM"),
                ("INS-CARNE", "Lomo de Res Porcionado 250g", "Corte madurado para asar", 18, "CAT-INSUM"),
                ("INS-POLLO", "Pechuga de Pollo 250g", "Filete de pechuga sin piel", 22, "CAT-INSUM"),
                ("INS-PAN", "Pan Brioche Artesanal", "Pan suave para sándwiches", 7, "CAT-INSUM"),
                ("INS-QUESO", "Queso Campesino 500g", "Queso fresco artesanal", 6, "CAT-INSUM"),
                ("INS-FRUTA", "Pulpa de Frutas Tropicales 1kg", "Coco, mango y maracuyá", 24, "CAT-INSUM"),
                ("INS-CHOC", "Chocolate Semiamargo 500g", "Cobertura 60% cacao", 15, "CAT-INSUM"),
            ]
            insumos = {}
            ins_creados = 0
            for dni_prod, nombre, desc, stock, cat_cod in insumos_data:
                prod, created = Producto.objects.get_or_create(
                    dni_producto=dni_prod,
                    defaults={
                        "nombre": nombre,
                        "descripcion": desc,
                        "precio": Decimal("0.00"),
                        "stock": stock,
                        "es_insumo": True,
                        "eliminado": False,
                        "categoria": categorias[cat_cod],
                    },
                )
                insumos[dni_prod] = prod
                if created:
                    ins_creados += 1

            # 4. Entradas de mercancía (si el insumo fue creado o no tiene entradas aún)
            entradas_data = [
                ("900100201", "INS-CAFE-ESP", 20, Decimal("18500"), date(2026, 11, 8)),
                ("900100202", "INS-LECHE", 40, Decimal("4200"), date(2026, 11, 14)),
                ("900100203", "INS-CARNE", 25, Decimal("12000"), date(2026, 11, 20)),
                ("900100203", "INS-POLLO", 25, Decimal("8500"), date(2026, 11, 25)),
                ("900100205", "INS-PAN", 15, Decimal("3200"), date(2026, 12, 1)),
                ("900100202", "INS-QUESO", 12, Decimal("9800"), date(2026, 12, 4)),
                ("900100204", "INS-FRUTA", 24, Decimal("11000"), date(2026, 12, 8)),
                ("900100201", "INS-CHOC", 15, Decimal("16000"), date(2026, 12, 11)),
            ]
            ent_creadas = 0
            for nit_prov, dni_ins, cant, precio_u, fecha_ent in entradas_data:
                ya_existe = EntradaProducto.objects.filter(
                    proveedor=proveedores[nit_prov],
                    producto=insumos[dni_ins],
                    fechaEntrada=fecha_ent,
                    cantidad=cant,
                ).exists()
                if not ya_existe:
                    ent = EntradaProducto.objects.create(
                        proveedor=proveedores[nit_prov],
                        producto=insumos[dni_ins],
                        cantidad=cant,
                        precio_compra_unidad=precio_u,
                        costo_total=precio_u * cant,
                    )
                    EntradaProducto.objects.filter(pk=ent.pk).update(fechaEntrada=fecha_ent)
                    ent_creadas += 1

            # 5. Platos del menú y recetas
            platos_data = [
                ("PLATO-101", "Capuchino Artesanal", "Espresso doble con leche vaporizada", Decimal("8500"), 45, "CAT-BEBID", [("INS-CAFE-ESP", 1), ("INS-LECHE", 1)]),
                ("PLATO-102", "Latte Vainilla", "Café espresso suave con vainilla natural", Decimal("9500"), 40, "CAT-BEBID", [("INS-CAFE-ESP", 1), ("INS-LECHE", 1)]),
                ("PLATO-103", "Bandeja Querencia", "Lomo asado, arroz, patacón, frijol y ensalada", Decimal("28000"), 30, "CAT-PLATO", [("INS-CARNE", 1)]),
                ("PLATO-104", "Pechuga a la Plancha", "Pechuga marinada con papas rústicas y ensalada", Decimal("24000"), 35, "CAT-PLATO", [("INS-POLLO", 1)]),
                ("PLATO-105", "Sándwich Club Brioche", "Pollo desmechado, queso campesino y vegetales", Decimal("18500"), 32, "CAT-DESAY", [("INS-PAN", 1), ("INS-QUESO", 1)]),
                ("PLATO-106", "Desayuno Campesino", "Huevos al gusto, arepa con queso y café", Decimal("16000"), 28, "CAT-DESAY", [("INS-QUESO", 1), ("INS-CAFE-ESP", 1)]),
                ("PLATO-107", "Limonada de Coco", "Bebida refrescante natural con crema de coco", Decimal("9000"), 50, "CAT-BEBID", [("INS-FRUTA", 1)]),
                ("PLATO-108", "Jugo Natural en Leche", "Pulpa natural de fruta fresca en leche", Decimal("7500"), 48, "CAT-BEBID", [("INS-FRUTA", 1), ("INS-LECHE", 1)]),
                ("PLATO-109", "Brownie con Helado", "Brownie tibio de chocolate semiamargo", Decimal("12000"), 25, "CAT-POSTR", [("INS-CHOC", 1)]),
                ("PLATO-110", "Torta de Almojábana", "Porción horneada de queso campesino", Decimal("8000"), 30, "CAT-POSTR", [("INS-QUESO", 1)]),
            ]
            platos = {}
            platos_creados = 0
            for dni_prod, nombre, desc, precio, stock, cat_cod, receta in platos_data:
                plato, created = Producto.objects.get_or_create(
                    dni_producto=dni_prod,
                    defaults={
                        "nombre": nombre,
                        "descripcion": desc,
                        "precio": precio,
                        "stock": stock,
                        "es_insumo": False,
                        "eliminado": False,
                        "categoria": categorias[cat_cod],
                    },
                )
                platos[dni_prod] = plato
                if created:
                    platos_creados += 1
                    for dni_ins, cant_ins in receta:
                        RecetaInsumo.objects.get_or_create(
                            plato=plato,
                            insumo=insumos[dni_ins],
                            defaults={"cantidad": cant_ins},
                        )

            # 6. 30 Pedidos realistas (26 facturados entre Nov y Dic 2026 + 4 pendientes)
            # Formato:
            # (ref, fecha, cliente, cedula, nit, direccion, dist_km, envio, metodo, iva_pct, items, facturar, eliminado_fac)
            pedidos_seed = [
                # --- Noviembre 2026 (8 facturas) ---
                ("SEED-PED-001", date(2026, 11, 10), "Andrés Felipe Morales", 3104512201, "1144010201", "Calle 5 # 24-18, Cali", 2.4, 5000, "Efectivo", 19, [("PLATO-103", 2), ("PLATO-107", 2)], True, False),
                ("SEED-PED-002", date(2026, 11, 12), "Valentina Ospina", 3156723302, "1144010202", "", 0.0, 0, "Tarjeta", 19, [("PLATO-101", 2), ("PLATO-110", 2)], True, False),
                ("SEED-PED-003", date(2026, 11, 15), "Sebastián Rojas", 3182344403, "900512300-1", "Carrera 66 # 10-45, Cali", 3.2, 6000, "Transferencia", 19, [("PLATO-104", 2), ("PLATO-108", 2), ("PLATO-109", 1)], True, False),
                ("SEED-PED-004", date(2026, 11, 18), "Camila Andrea Pérez", 3128915504, "1144010204", "", 0.0, 0, "Efectivo", 19, [("PLATO-106", 2), ("PLATO-102", 2)], True, False),
                ("SEED-PED-005", date(2026, 11, 21), "Juan Camilo Herrera", 3174456605, "1144010205", "Avenida Pasoancho # 52-14", 2.8, 5000, "Tarjeta", 19, [("PLATO-103", 1), ("PLATO-105", 2), ("PLATO-107", 3)], True, False),
                ("SEED-PED-006", date(2026, 11, 24), "María José Quintero", 3009127706, "1144010206", "", 0.0, 0, "Transferencia", 19, [("PLATO-101", 3), ("PLATO-109", 2)], True, False),
                ("SEED-PED-007", date(2026, 11, 27), "Diego Alejandro Valencia", 3113348807, "900887651-2", "Calle 9 # 38-20, Cali", 1.9, 4000, "Efectivo", 19, [("PLATO-104", 3), ("PLATO-107", 3)], True, False),
                ("SEED-PED-008", date(2026, 11, 29), "Sofía Delgado", 3167789908, "1144010208", "", 0.0, 0, "Tarjeta", 19, [("PLATO-105", 2), ("PLATO-102", 2), ("PLATO-110", 1)], True, False),

                # --- Diciembre 2026 (18 facturas en múltiples días para RF-92, RF-93 y RF-94) ---
                ("SEED-PED-009", date(2026, 12, 1), "Julián Esteban Giraldo", 3142231009, "1144020009", "Carrera 39 # 5B-12, Cali", 2.1, 5000, "Efectivo", 19, [("PLATO-103", 2), ("PLATO-107", 2)], True, False),
                ("SEED-PED-010", date(2026, 12, 2), "Paula Andrea Mejía", 3195561010, "1144020010", "", 0.0, 0, "Transferencia", 19, [("PLATO-106", 3), ("PLATO-101", 3)], True, False),
                ("SEED-PED-011", date(2026, 12, 3), "Mateo Castaño", 3108891011, "1144020011", "Calle 13 # 70-25, Cali", 4.0, 7000, "Tarjeta", 19, [("PLATO-104", 2), ("PLATO-103", 1), ("PLATO-108", 3)], True, False),
                ("SEED-PED-012", date(2026, 12, 4), "Natalia Bedoya", 3134451012, "1144020012", "", 0.0, 0, "Efectivo", 19, [("PLATO-102", 2), ("PLATO-109", 2)], True, False),
                ("SEED-PED-013", date(2026, 12, 5), "Cristian David López", 3159901013, "901234567-8", "Carrera 100 # 11-60, Cali", 4.5, 7000, "Transferencia", 19, [("PLATO-103", 3), ("PLATO-104", 2), ("PLATO-107", 5)], True, False),
                ("SEED-PED-014", date(2026, 12, 5), "Daniela Fernanda Ríos", 3181121014, "1144020014", "", 0.0, 0, "Efectivo", 19, [("PLATO-105", 1), ("PLATO-101", 2)], True, False),
                ("SEED-PED-015", date(2026, 12, 7), "Felipe Ramírez", 3126671015, "1144020015", "Calle 16 # 55-30, Cali", 2.5, 5000, "Tarjeta", 19, [("PLATO-104", 2), ("PLATO-109", 1)], True, False),
                ("SEED-PED-016", date(2026, 12, 8), "Isabella Muñoz", 3173341016, "1144020016", "", 0.0, 0, "Efectivo", 19, [("PLATO-106", 2), ("PLATO-108", 2), ("PLATO-110", 2)], True, False),
                ("SEED-PED-017", date(2026, 12, 9), "Nicolás Salazar", 3015561017, "1144020017", "Avenida 6N # 28-15, Cali", 3.6, 6000, "Transferencia", 19, [("PLATO-103", 2), ("PLATO-105", 1), ("PLATO-107", 2)], True, False),
                ("SEED-PED-018", date(2026, 12, 10), "Gabriela Torres", 3162211018, "1144020018", "", 0.0, 0, "Tarjeta", 19, [("PLATO-101", 4), ("PLATO-110", 3)], True, False),
                ("SEED-PED-019", date(2026, 12, 11), "Santiago Álvarez", 3119981019, "900765432-1", "Carrera 44 # 9C-10, Cali", 1.8, 4000, "Efectivo", 19, [("PLATO-104", 3), ("PLATO-107", 3), ("PLATO-109", 2)], True, False),
                ("SEED-PED-020", date(2026, 12, 12), "Manuela Restrepo", 3147761020, "1144020020", "", 0.0, 0, "Transferencia", 19, [("PLATO-103", 2), ("PLATO-102", 2)], True, False),
                ("SEED-PED-021", date(2026, 12, 12), "Esteban Córdoba", 3103321021, "1144020021", "Calle 25 # 4N-12, Cali", 3.1, 6000, "Tarjeta", 19, [("PLATO-105", 3), ("PLATO-108", 3)], True, False),
                ("SEED-PED-022", date(2026, 12, 13), "Carolina Velasco", 3186651022, "1144020022", "", 0.0, 0, "Efectivo", 19, [("PLATO-106", 2), ("PLATO-101", 2), ("PLATO-109", 1)], True, False),
                ("SEED-PED-023", date(2026, 12, 14), "Mauricio Arias", 3154431023, "1144020023", "Carrera 50 # 14-80, Cali", 2.2, 5000, "Tarjeta", 19, [("PLATO-103", 2), ("PLATO-104", 1), ("PLATO-107", 3)], True, False),
                ("SEED-PED-024", date(2026, 12, 15), "Laura Gómez", 3129981024, "1144020024", "Calle 5 # 20-10, Cali", 1.5, 4000, "Efectivo", 19, [("PLATO-103", 2), ("PLATO-107", 2), ("PLATO-109", 1)], True, False),
                ("SEED-PED-025", date(2026, 12, 15), "Alejandro Cardona", 3178871025, "1144020025", "", 0.0, 0, "Transferencia", 19, [("PLATO-104", 2), ("PLATO-102", 2), ("PLATO-110", 2)], True, False),
                # 1 factura en papelera para probar restauración en Papelera
                ("SEED-PED-026", date(2026, 12, 13), "Cliente Prueba Papelera", 3001112233, "222222222222", "", 0.0, 0, "Efectivo", 19, [("PLATO-101", 1), ("PLATO-110", 1)], True, True),

                # --- 4 Pedidos pendientes (sin facturar) para probar emitir factura y caja ---
                ("SEED-PED-027", date(2026, 12, 14), "Diana Marcela Soto", 3191234501, "1144030001", "Calle 14 # 34-22, Cali", 2.0, 5000, "Efectivo", 19, [("PLATO-103", 1), ("PLATO-107", 1)], False, False),
                ("SEED-PED-028", date(2026, 12, 15), "Héctor Fabio Mina", 3169876502, "1144030002", "", 0.0, 0, "Tarjeta", 19, [("PLATO-105", 2), ("PLATO-101", 2)], False, False),
                ("SEED-PED-029", date(2026, 12, 15), "Lucía Fernanda Cruz", 3114567803, "1144030003", "Carrera 56 # 9-15, Cali", 2.7, 5000, "Transferencia", 19, [("PLATO-104", 2), ("PLATO-109", 2)], False, False),
                ("SEED-PED-030", date(2026, 12, 15), "Óscar Eduardo Pineda", 3147891204, "1144030004", "", 0.0, 0, "Efectivo", 19, [("PLATO-106", 2), ("PLATO-108", 2), ("PLATO-110", 1)], False, False),
            ]

            pedidos_creados = 0
            facturas_creadas = 0
            consecutivo_fac = 100

            for (
                ref,
                fecha_ped,
                cliente,
                cedula,
                nit_cli,
                direccion,
                dist_km,
                envio,
                metodo,
                iva_pct,
                items_ped,
                debe_facturar,
                en_papelera,
            ) in pedidos_seed:
                if Pedido.objects.filter(wompi_transaction_id=ref).exists():
                    continue

                pedido = Pedido.objects.create(
                    fecha=fecha_ped,
                    estado="Pagado" if debe_facturar else "Pendiente",
                    responsableRecepcion=usuario.nombre,
                    direccionEnvio=direccion or None,
                    distancia_km=dist_km,
                    costo_envio=Decimal(str(envio)),
                    wompi_transaction_id=ref,
                    usuario=usuario,
                )
                pedidos_creados += 1

                subtotal_items = Decimal("0.00")
                for dni_plato, cant in items_ped:
                    plato = platos[dni_plato]
                    sub_linea = (plato.precio * cant).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    subtotal_items += sub_linea
                    DetallePedido.objects.create(
                        cantidad=cant,
                        subtotal=sub_linea,
                        consumos_insumos=[{"producto_id": plato.dni_producto, "cantidad": cant}],
                        cliente=cliente,
                        cedulaCliente=cedula,
                        pedido=pedido,
                        producto=plato,
                    )
                    MovimientoInventario.objects.create(
                        producto=plato,
                        pedido=pedido,
                        tipo=MovimientoInventario.Tipo.SALIDA,
                        cantidad=cant,
                        motivo="Venta",
                    )

                if debe_facturar:
                    consecutivo_fac += 1
                    num_factura = f"FAC-{consecutivo_fac:04d}"
                    while Factura.objects.filter(numero_factura=num_factura).exists():
                        consecutivo_fac += 1
                        num_factura = f"FAC-{consecutivo_fac:04d}"

                    subtotal_base = (subtotal_items + Decimal(str(envio))).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    iva_val = ((subtotal_base * Decimal(str(iva_pct))) / Decimal("100")).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    total_val = (subtotal_base + iva_val).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )

                    if metodo.lower() == "efectivo":
                        # Redondear hacia arriba al billete de $5.000 más cercano para simular cambio realista
                        billete = Decimal("5000")
                        recibido = ((total_val // billete) + 1) * billete
                        cambio = (recibido - total_val).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    else:
                        recibido = total_val
                        cambio = Decimal("0.00")

                    factura = Factura.objects.create(
                        numero_factura=num_factura,
                        eliminado=en_papelera,
                        nit_cliente=nit_cli,
                        razon_social=cliente,
                        metodo_pago=metodo,
                        subtotal=subtotal_base,
                        iva=iva_val,
                        total=total_val,
                        monto_recibido=recibido,
                        cambio=cambio,
                        pedido=pedido,
                    )
                    Factura.objects.filter(pk=factura.pk).update(fecha=fecha_ped)

                    Facturacion.objects.create(
                        tipo=f"Venta ({metodo})",
                        monto=total_val,
                        pedido=pedido,
                        fecha=fecha_ped,
                        factura=factura,
                    )
                    facturas_creadas += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Datos de prueba cargados correctamente: "
                f"{cat_creadas} categorías, {prov_creados} proveedores, "
                f"{ins_creados} insumos, {ent_creadas} entradas, "
                f"{platos_creados} platos, {pedidos_creados} pedidos y {facturas_creadas} facturas."
            )
        )
