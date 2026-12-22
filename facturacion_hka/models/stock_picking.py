
import json
import logging
import re
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import requests
from odoo import _, fields, models
from odoo.exceptions import UserError
import pytz

_logger = logging.getLogger(__name__)


class StockPicking(models.Model):
    _inherit = "stock.picking"

    hka_guia_state = fields.Selection(
        [
            ("draft", "No enviado"),
            ("sent", "Enviado"),
            ("error", "Con error"),
        ],
        string="Estado Guía HKA",
        default="draft",
        copy=False,
        tracking=True,
    )
    hka_guia_transaction_id = fields.Char(string="Transacción Guía HKA", copy=False)
    hka_guia_document_number = fields.Char(string="Número Guía HKA", copy=False)
    hka_guia_control_number = fields.Char(string="Número Control Guía HKA", copy=False)
    hka_guia_last_message = fields.Char(string="Mensaje Guía HKA", copy=False)
    hka_guia_request_json = fields.Text(string="Payload Guía Enviado", copy=False)
    hka_guia_response_json = fields.Text(string="Respuesta Guía HKA", copy=False)
    hka_guia_pdf_file = fields.Binary(string="PDF Guía HKA", attachment=True, copy=False)
    hka_guia_pdf_filename = fields.Char(string="Nombre PDF Guía HKA", copy=False)
    
    # Campos para la guía de despacho
    hka_motivo_traslado = fields.Selection(
        [
            ("01", "Venta"),
            ("02", "Traslado entre almacenes"),
            ("03", "Devolución"),
            ("04", "Consignación"),
            ("05", "Reposición"),
            ("06", "Importación"),
            ("07", "Exportación"),
            ("08", "Muestra"),
            ("09", "Bonificación"),
            ("10", "Otros"),
        ],
        string="Motivo Traslado",
        default="01",
    )
    hka_descripcion_servicio = fields.Char(string="Descripción Servicio", default="Transporte de mercancías")
    hka_tipo_producto = fields.Char(string="Tipo Producto", default="Mercancías")
    hka_origen_producto = fields.Char(string="Origen Producto")
    hka_peso_volumen_total = fields.Char(string="Peso/Volumen Total")
    hka_destino_producto = fields.Char(string="Destino Producto")
    hka_guia_observaciones = fields.Text(string="Observaciones Guía HKA")
    
    # Conductor
    hka_conductor_nombre = fields.Char(string="Nombre Conductor")
    hka_conductor_tipo_identificacion = fields.Selection(
        [
            ("V", "V"),
            ("G", "G"),
            ("C", "C"),
            ("J", "J"),
            ("E", "E"),
            ("P", "P"),
        ],
        string="Tipo Identificación Conductor",
        default="V",
    )
    hka_conductor_numero_identificacion = fields.Char(string="Número Identificación Conductor")
    hka_conductor_tipo_licencia = fields.Char(string="Tipo Licencia")
    hka_conductor_info_contacto = fields.Char(string="Info Contacto Conductor")
    
    # Vehículo
    hka_vehiculo_tipo = fields.Char(string="Tipo Vehículo")
    hka_vehiculo_numero_transporte = fields.Char(string="Número Transporte")
    hka_vehiculo_placa = fields.Char(string="Placa Vehículo")
    
    # Transportista
    hka_transportista_razon_social = fields.Char(string="Razón Social Transportista")
    hka_transportista_numero_identificacion = fields.Char(string="Número Identificación Transportista")
    hka_transportista_domicilio_fiscal = fields.Char(string="Domicilio Fiscal Transportista")

    def _hka_format_amount(self, value):
        return "%.2f" % (value or 0.0)

    def _hka_format_date(self, value):
        date_value = fields.Date.to_date(value) if value else fields.Date.context_today(self)
        return date_value.strftime("%d/%m/%Y")

    def _hka_format_time(self):
        caracas_tz = pytz.timezone('America/Caracas')
        # Obtén la hora actual en UTC y luego conviértela a Caracas
        now_utc = datetime.utcnow().replace(tzinfo=pytz.UTC)
        now_local = now_utc.astimezone(caracas_tz)
        ampm = "am" if now_local.hour < 12 else "pm"
        hour12 = now_local.hour % 12
        if hour12 == 0:
            hour12 = 12
        return "%02d:%02d:%02d %s" % (hour12, now_local.minute, now_local.second, ampm)

    def _hka_partner_identification(self, partner):
        vat = (partner.vat or "").replace("-", "").replace(" ", "")
        if vat:
            id_type = vat[0].upper()
            id_number = vat[1:] if len(vat) > 1 else vat
            if id_type not in {"V", "G", "C", "J", "E", "P"}:
                id_type = "J"
        else:
            id_type = "J"
            id_number = str(partner.id)
        return id_type, id_number

    def _hka_get_document_number(self):
        self.ensure_one()
        number = self.name or ""
        # Extraer solo los números de la secuencia
        number = "".join(c for c in number if c.isdigit())
        if not number:
            number = str(self.id)
        else:
            # Añadir el ID del tipo de operación como prefijo numérico para evitar duplicados
            # Ej. Si el tipo es 2 (OUT) y la secuencia 00006 -> 200006
            number = str(self.picking_type_id.id) + number
            
        return number[:19]

    def _hka_get_partner_address(self, partner, include_name=False):
        if not partner:
            return ""
        name = partner.display_name or partner.name or ""
        parts = [partner.street, partner.street2, partner.city, partner.state_id.name if partner.state_id else ""]
        street_addr = ", ".join([str(p).strip() for p in parts if p and str(p).strip()])
        
        if include_name and name:
            if street_addr:
                addr = "%s, %s" % (name, street_addr)
            else:
                addr = name
        else:
            if street_addr:
                addr = street_addr
            elif partner.contact_address and partner.contact_address.strip():
                addr = ", ".join([line.strip() for line in partner.contact_address.split("\n") if line.strip()])
            else:
                addr = name
        return addr

    def _hka_prepare_guia_payload(self):
        self.ensure_one()
        partner = self.partner_id.commercial_partner_id if self.partner_id else self.company_id.partner_id
        id_type, id_number = self._hka_partner_identification(partner)

        # Obtener líneas del picking
        lines = self.move_ids.filtered(lambda m: m.state != 'cancel')
        
        # Calcular peso total si no está especificado
        peso_total = self.hka_peso_volumen_total
        if not peso_total:
            total_weight = sum(line.product_id.weight * line.quantity for line in lines)
            peso_total = "%.2f kg" % total_weight if total_weight > 0 else "0.00 kg"

        # Buscar el pedido de venta asociado
        sale_order = False
        if self.sale_id:
            sale_order = self.sale_id
        elif self.move_ids and self.move_ids[0].sale_line_id:
            sale_order = self.move_ids[0].sale_line_id.order_id

        # Función auxiliar robusta para obtener el almacén de una ubicación
        def _get_warehouse(location):
            if not location:
                return False
            if hasattr(location, 'warehouse_id') and location.warehouse_id:
                return location.warehouse_id
            
            wh = self.env['stock.warehouse'].search([
                '|',
                ('view_location_id', 'parent_of', location.id),
                ('lot_stock_id', 'parent_of', location.id)
            ], limit=1)
            if wh:
                return wh
                
            loc_name = location.display_name or ""
            if loc_name:
                warehouses = self.env['stock.warehouse'].search([('company_id', '=', self.company_id.id)])
                for w in warehouses:
                    if w.code and loc_name.startswith(w.code):
                        return w
                    if loc_name.startswith(w.name):
                        return w
            return False

        def _get_real_dest_warehouse(picking):
            wh = _get_warehouse(picking.location_dest_id)
            if wh:
                return wh
            # Si es una ubicación de tránsito o sin almacén directo, buscar el destino final en la cadena de movimientos
            for move in picking.move_ids:
                curr_moves = move.move_dest_ids
                while curr_moves:
                    wh = _get_warehouse(curr_moves[0].location_dest_id)
                    if wh:
                        return wh
                    curr_moves = curr_moves[0].move_dest_ids
            return False

        dest_warehouse = _get_real_dest_warehouse(self)
        src_warehouse = _get_warehouse(self.location_id)

        if not src_warehouse:
            src_warehouse = self.picking_type_id.warehouse_id or (sale_order.warehouse_id if sale_order else False)
        if not src_warehouse and hasattr(self, 'warehouse_id') and self.warehouse_id:
            src_warehouse = self.warehouse_id

        # Determinar si es un traslado interno / entre almacenes o una venta
        # Consideramos traslado interno si no hay partner, si el partner es la compañía, o si el tipo es interno
        is_transfer = (
            self.hka_motivo_traslado == "02"
            or self.picking_type_id.code == "internal"
            or not self.partner_id
            or (self.partner_id and self.partner_id.id == self.company_id.partner_id.id)
            or (not sale_order and self.location_dest_id.usage in ("internal", "transit"))
        )

        # Determinar partner del almacén (preferencia: destino si existe, luego origen/picking)
        warehouse_partner = False
        if dest_warehouse and dest_warehouse.partner_id:
            warehouse_partner = dest_warehouse.partner_id
        elif src_warehouse and src_warehouse.partner_id:
            warehouse_partner = src_warehouse.partner_id
        elif sale_order and sale_order.warehouse_id and sale_order.warehouse_id.partner_id:
            warehouse_partner = sale_order.warehouse_id.partner_id

        # Obtener dirección de origen y destino por defecto
        origen = (src_warehouse and (self._hka_get_partner_address(src_warehouse.partner_id) or src_warehouse.name)) or self.location_id.name or "Origen"
        destino = self.location_dest_id.name or ""
        if self.partner_id:
            destino = self._hka_get_partner_address(self.partner_id)

        # Determinar el partner de entrega
        shipping_partner = False
        if sale_order and sale_order.partner_shipping_id:
            shipping_partner = sale_order.partner_shipping_id
        elif self.partner_id:
            shipping_partner = self.partner_id

        # Construir Dirección de Entrega según el tipo de operación:
        direccion_entrega = ""
        if is_transfer:
            # En traslados entre almacenes, la dirección de entrega DEBE ser la del almacén destino
            if dest_warehouse and dest_warehouse.partner_id:
                direccion_entrega = self._hka_get_partner_address(dest_warehouse.partner_id, include_name=True)
            elif warehouse_partner:
                direccion_entrega = self._hka_get_partner_address(warehouse_partner, include_name=True)
        else:
            # En ventas a clientes, la dirección de entrega es la dirección del cliente (sin prefijo de nombre de almacén)
            if shipping_partner:
                direccion_entrega = self._hka_get_partner_address(shipping_partner, include_name=False)
            elif warehouse_partner:
                direccion_entrega = self._hka_get_partner_address(warehouse_partner, include_name=False)

        if not direccion_entrega and self.hka_destino_producto:
            direccion_entrega = self.hka_destino_producto

        # Obtener Código SICA del partner principal, picking partner, almacén o partner de entrega
        partner_sica = getattr(partner, 'sica', False) or False
        picking_partner_sica = getattr(self.partner_id, 'sica', False) if self.partner_id else False
        wh_sica = (getattr(warehouse_partner, 'sica', False) if warehouse_partner else False) or \
                  (getattr(warehouse_partner.parent_id, 'sica', False) if (warehouse_partner and warehouse_partner.parent_id) else False)
        shp_sica = (getattr(shipping_partner, 'sica', False) if shipping_partner else False) or \
                   (getattr(shipping_partner.parent_id, 'sica', False) if (shipping_partner and shipping_partner.parent_id) else False)

        if is_transfer:
            sica_code = wh_sica or partner_sica or picking_partner_sica or shp_sica
        else:
            sica_code = shp_sica or partner_sica or picking_partner_sica or wh_sica

        # Formatear dirección principal para el comprador (incluye \nSICA: ... para la cabecera HKA)
        if is_transfer:
            if src_warehouse and src_warehouse.partner_id:
                street_address = self._hka_get_partner_address(src_warehouse.partner_id, include_name=False)
            else:
                street_address = self._hka_get_partner_address(self.company_id.partner_id, include_name=False)
        else:
            street_address = partner.street or partner.contact_address or "Sin dirección"
            
        comprador_direccion = "%s\nSICA: %s" % (street_address, sica_code or "-")

        # El campo Dirección Entrega es explícito y solo se enviará si logramos ubicarlo
        if is_transfer and dest_warehouse and dest_warehouse.partner_id:
            # Forzar la direccion del almacén destino real
            direccion_entrega_real = self._hka_get_partner_address(dest_warehouse.partner_id, include_name=True)
            if direccion_entrega_real:
                direccion_entrega = direccion_entrega_real

        # Añadir código SICA a la dirección de entrega si existe
        sica_entrega = (wh_sica if is_transfer else shp_sica) or wh_sica or shp_sica
        if sica_entrega and direccion_entrega and ("SICA:" not in direccion_entrega):
            direccion_entrega += " SICA: %s" % sica_entrega

        telefono_comprador = partner.phone or partner.mobile or (self.partner_id.phone or self.partner_id.mobile if self.partner_id else "") or ""

        # Calcular montos basados en el pedido de venta asociado
        def _hka_round(value):
            return Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        def _hka_fmt_decimal(value):
            return format(value, "0.2f")

        # OPTIMIZACIÓN: Pre-calcular mapeo de lineas de venta por producto para busqueda O(1) y pre-calcular tasas de impuestos
        # Esto evita iterar sobre sale_order.order_line repetidas veces por cada linea de picking (N*M complejidad)
        sale_line_info_by_product = {}
        if sale_order:
            for sl in sale_order.order_line:
                tax_rate_val = 0.0
                for tax in sl.tax_id:
                    if tax.amount_type == "percent" and tax.amount:
                        tax_rate_val = tax.amount
                        break
                    elif tax.amount_type == "group":
                        for child in tax.children_tax_ids:
                            if child.amount_type == "percent" and child.amount:
                                tax_rate_val = child.amount
                                break
                
                sale_line_info_by_product[sl.product_id.id] = {
                    'price_unit': sl.price_unit,
                    'tax_rate': tax_rate_val
                }

        # Calcular totales usando precios del pedido de venta o del producto
        total_gravado_base = Decimal("0.00")
        total_exento_base = Decimal("0.00")
        total_iva = Decimal("0.00")
        total_base = Decimal("0.00")
        items_total_por_codigo = {"G": Decimal("0.00"), "R": Decimal("0.00"), "E": Decimal("0.00"), "X": Decimal("0.00")}
        items_iva_por_codigo = {"G": Decimal("0.00"), "R": Decimal("0.00"), "E": Decimal("0.00"), "X": Decimal("0.00")}

        detail_lines = []
        for idx, line in enumerate(lines, start=1):
            # Obtener precio unitario del pedido de venta o del producto
            unit_price = Decimal("0.00")
            tax_rate = 0.0
            
            if sale_order:
                # Buscar la línea del pedido correspondiente (Optimizado O(1))
                sl_info = sale_line_info_by_product.get(line.product_id.id)
                if sl_info:
                    unit_price = _hka_round(sl_info['price_unit'])
                    tax_rate = sl_info['tax_rate']
                else:
                    # No se encontró línea en el pedido, usar precio estándar del producto
                    unit_price = _hka_round(line.product_id.list_price or 1)
            else:
                # Transferencia entre almacenes: usar precio estándar del producto
                unit_price = _hka_round(line.product_id.list_price or 1)
            
            qty = _hka_round(line.quantity or line.product_uom_qty)
            
            # Asignación de código de impuesto según tasa
            if tax_rate == 16.0:
                codigo_impuesto = "G"
            elif tax_rate == 8.0:
                codigo_impuesto = "R"
            elif tax_rate > 0.0:
                codigo_impuesto = "G"
            else:
                codigo_impuesto = "E"
            
            # Cálculos
            subtotal_line = _hka_round(unit_price * qty)
            iva_line = Decimal("0.00")
            if codigo_impuesto in ("G", "R"):
                iva_line = _hka_round(subtotal_line * (Decimal(str(tax_rate)) / Decimal("100")))
                total_gravado_base += subtotal_line
                total_iva += iva_line
            else:
                total_exento_base += subtotal_line
            
            items_total_por_codigo[codigo_impuesto] += subtotal_line
            items_iva_por_codigo[codigo_impuesto] += iva_line
            total_base += subtotal_line
            total_line = _hka_round(subtotal_line + iva_line)

            detail_lines.append({
                "numeroLinea": str(idx),
                "codigoPLU": line.product_id.default_code or "",
                "descripcion": line.product_id.name[:100],
                "cantidad": _hka_fmt_decimal(qty),
                "precioUnitario": _hka_fmt_decimal(unit_price),
                "precioItem": _hka_fmt_decimal(subtotal_line),
                "codigoImpuesto": codigo_impuesto,
                "tasaIVA": _hka_fmt_decimal(tax_rate),
                "valorIVA": _hka_fmt_decimal(iva_line),
                "valorTotalItem": _hka_fmt_decimal(total_line),
            })

        # Calcular impuestos subtotal
        impuestos_subtotal = []
        for codigo, monto in items_total_por_codigo.items():
            if monto > Decimal("0.00"):
                alicuota = "00.00"
                if codigo == "G":
                    alicuota = "16.00"
                elif codigo == "R":
                    alicuota = "08.00"
                
                valor_imp = items_iva_por_codigo.get(codigo, Decimal("0.00"))
                impuestos_subtotal.append({
                    "codigoTotalImp": codigo,
                    "alicuotaImp": alicuota,
                    "baseImponibleImp": _hka_fmt_decimal(monto),
                    "valorTotalImp": _hka_fmt_decimal(valor_imp),
                })

        subtotal_total = total_base
        monto_total_con_iva = _hka_round(subtotal_total + total_iva)
        total_apagar = monto_total_con_iva

        transaccion = "ODOOGUIA%s%s" % (self.id, datetime.now().strftime("%Y%m%d%H%M%S"))

        info_adicional = [
            {
                "campo": "ReferenciaInterna",
                "valor": self.name or ""
            },
        ]
        if direccion_entrega:
            info_adicional.append({
                "campo": "DireccionEntrega",
                "valor": direccion_entrega[:250]
            })

        if sale_order:
            if sale_order.user_id:
                info_adicional.append({
                    "campo": "Vendedor",
                    "valor": sale_order.user_id.name or ""
                })
            if sale_order.payment_term_id:
                info_adicional.append({
                    "campo": "Termino de Pago",
                    "valor": sale_order.payment_term_id.name or ""
                })
        elif getattr(self, 'user_id', False) and self.user_id:
            info_adicional.append({
                "campo": "Vendedor",
                "valor": self.user_id.name or ""
            })
        elif partner and partner.user_id:
            info_adicional.append({
                "campo": "Vendedor",
                "valor": partner.user_id.name or ""
            })

        obs_text = (self.hka_guia_observaciones or "").strip()
        if not obs_text and getattr(self, "note", False):
            obs_text = re.sub(r"<[^>]+>", "", self.note).strip()
        if obs_text:
            info_adicional.append({
                "campo": "Observaciones",
                "valor": obs_text[:255],
            })

        payload = {
            "documentoElectronico": {
                "encabezado": {
                    "identificacionDocumento": {
                        "tipoDocumento": "04",  # Tipo para guía de despacho/nota de entrega
                        "serie": self.company_id.hka_serie or "",
                        "numeroDocumento": self._hka_get_document_number(),
                        "fechaEmision": self._hka_format_date(self.scheduled_date or self.date_done),
                        "horaEmision": self._hka_format_time(),
                        "tipoDeVenta": "CONTADO",
                        "moneda": "VES",
                        "transaccionId": transaccion,
                    },
                    "comprador": {
                        "tipoIdentificacion": id_type,
                        "numeroIdentificacion": id_number,
                        "razonSocial": partner.name or "Consumidor Final",
                        "direccion": comprador_direccion,
                        "direccionEntrega": direccion_entrega[:250] if direccion_entrega else None,
                        "pais": partner.country_id.code or "VE",
                        "telefono": [telefono_comprador] if telefono_comprador else [],
                    },
                    "totales": {
                        "nroItems": str(len(detail_lines) or 1),
                        "montoGravadoTotal": _hka_fmt_decimal(total_gravado_base),
                        "montoExentoTotal": _hka_fmt_decimal(total_exento_base),
                        "subtotalAntesDescuento": _hka_fmt_decimal(subtotal_total),
                        "totalDescuento": None,
                        "subtotal": _hka_fmt_decimal(subtotal_total),
                        "totalIVA": _hka_fmt_decimal(total_iva),
                        "montoTotalConIVA": _hka_fmt_decimal(monto_total_con_iva),
                        "totalAPagar": _hka_fmt_decimal(total_apagar),
                        "impuestosSubtotal": impuestos_subtotal,
                    },
                },
                "detallesItems": detail_lines,
                "guiaDespacho": {
                    "esGuiaDespacho": "1",
                    "motivoTraslado": self.hka_motivo_traslado or "01",
                    "descripcionServicio": self.hka_descripcion_servicio or "Transporte de mercancías",
                    "tipoProducto": self.hka_tipo_producto or "Mercancías",
                    "origenProducto": self.hka_origen_producto or origen,
                    "pesoOVolumenTotal": peso_total,
                    "destinoProducto": self.hka_destino_producto or direccion_entrega or destino,
                    "conductor": {
                        "nombreCompleto": self.hka_conductor_nombre or "",
                        "tipoIdentificacion": self.hka_conductor_tipo_identificacion or "V",
                        "numeroIdentificacion": self.hka_conductor_numero_identificacion or "",
                        "tipoLicencia": self.hka_conductor_tipo_licencia or "",
                        "infoContacto": self.hka_conductor_info_contacto or "",
                    } if self.hka_conductor_nombre else None,
                    "vehiculo": {
                        "tipoVehiculo": self.hka_vehiculo_tipo or "",
                        "numeroTransporte": self.hka_vehiculo_numero_transporte or "",
                        "numeroPlaca": self.hka_vehiculo_placa or "",
                    } if self.hka_vehiculo_placa else None,
                    "transportista": {
                        "razonSocial": self.hka_transportista_razon_social or "",
                        "numeroIdentificacion": self.hka_transportista_numero_identificacion or "",
                        "domicilioFiscal": self.hka_transportista_domicilio_fiscal or "",
                    } if self.hka_transportista_razon_social else None,
                },
                "infoAdicional": info_adicional,
                "esMinimo": False,
            }
        }

        _logger.info(
            "HKA Guía payload debug: picking_id=%s name=%s payload=%s",
            self.id,
            self.name,
            json.dumps(payload, ensure_ascii=False),
        )
        return payload, transaccion

    def action_send_hka_guia(self):
        for picking in self:
            if picking.hka_guia_state == "sent":
                raise UserError(_("Esta guía ya fue emitida exitosamente a HKA."))
            if picking.state != "done":
                raise UserError(_("Primero debes validar la transferencia."))

            payload, transaccion = picking._hka_prepare_guia_payload()
            picking.hka_guia_request_json = json.dumps(payload, indent=2, ensure_ascii=False)

            token = picking.company_id.hka_get_token()
            endpoint = "%s/api/Emision" % picking.company_id.hka_api_url.rstrip("/")
            headers = {
                "Authorization": "Bearer %s" % token,
                "Content-Type": "application/json",
            }

            try:
                response = requests.post(
                    endpoint,
                    headers=headers,
                    json=payload,
                    timeout=picking.company_id.hka_timeout or 30,
                )
                response.raise_for_status()
                data = response.json()
            except requests.RequestException as exc:
                err_text = ""
                if exc.response is not None:
                    err_text = exc.response.text
                
                picking.write(
                    {
                        "hka_guia_state": "error",
                        "hka_guia_last_message": str(exc),
                        "hka_guia_response_json": err_text,
                    }
                )
                raise UserError(_("Error al emitir guía en HKA:\n%s\nDetalle:\n%s") % (exc, err_text)) from exc
            except ValueError as exc:
                picking.write(
                    {
                        "hka_guia_state": "error",
                        "hka_guia_last_message": "Respuesta no JSON",
                    }
                )
                raise UserError(_("HKA respondió un contenido no JSON.")) from exc

            code = data.get("codigo")
            result = data.get("resultado") or {}
            success = bool(result) or code in {0, 200, "0", "00", "200"}
            picking_vals = {
                "hka_guia_response_json": json.dumps(data, indent=2, ensure_ascii=False),
                "hka_guia_transaction_id": result.get("transaccionId") or transaccion,
                "hka_guia_document_number": result.get("numeroDocumento"),
                "hka_guia_control_number": result.get("numeroControl"),
                "hka_guia_last_message": data.get("mensaje"),
                "hka_guia_state": "sent" if success else "error",
            }
            picking.write(picking_vals)

            if not success:
                error_msg = data.get("mensaje", "")
                validaciones = data.get("validaciones", [])
                
                detalles = "\n".join(validaciones) if isinstance(validaciones, list) else str(validaciones)
                
                raise UserError(
                    _("HKA respondió con error: %s\n\nDetalle (Validaciones):\n%s") % (error_msg, detalles)
                )

            # Descargar automáticamente el PDF
            picking.action_download_hka_guia_pdf()

        if len(self) == 1:
            download_action = {
                "type": "ir.actions.act_url",
                "url": "/web/content/stock.picking/%s/hka_guia_pdf_file/%s?download=true" % (self.id, self.hka_guia_pdf_filename),
                "target": "self",
            }

            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": _("Emisión de Guía HKA Exitosa"),
                    "message": _("La guía de despacho fue emitida en HKA. Iniciando descarga del PDF..."),
                    "type": "success",
                    "sticky": False,
                    "next": download_action,
                }
            }

        return True

    def action_download_hka_guia_pdf(self):
        for picking in self:
            if picking.hka_guia_state != "sent" or not picking.hka_guia_document_number:
                raise UserError(_("La guía debe estar emitida exitosamente en HKA para descargar su PDF."))

            token = picking.company_id.hka_get_token()
            endpoint = "%s/api/DescargaArchivo" % picking.company_id.hka_api_url.rstrip("/")
            
            headers = {
                "Authorization": "Bearer %s" % token,
                "Content-Type": "application/json",
            }
            payload = {
                "serie": picking.company_id.hka_serie or "",
                "numeroDocumento": picking.hka_guia_document_number,
                "tipoDocumento": "04",  # Guía de despacho/nota de entrega
                "tipoArchivo": "PDF",
            }
            
            try:
                response = requests.post(endpoint, headers=headers, json=payload, timeout=picking.company_id.hka_timeout or 30)
                response.raise_for_status()
                data = response.json()
            except requests.RequestException as exc:
                err_text = exc.response.text if exc.response is not None else str(exc)
                raise UserError(_("Error de red al intentar descargar PDF desde HKA:\n%s") % err_text)
            except ValueError:
                raise UserError(_("HKA respondió un contenido no JSON al intentar descargar el PDF."))

            pdf_base64 = data.get("archivo")
            if pdf_base64:
                picking.write({
                    "hka_guia_pdf_file": pdf_base64,
                    "hka_guia_pdf_filename": "HKA_Guia_%s.pdf" % picking.hka_guia_document_number,
                })
            else:
                error_msg = data.get("mensaje", "No se encontró el archivo PDF en la respuesta.")
                raise UserError(_("HKA no devolvió el archivo PDF.\nDetalle: %s") % error_msg)
