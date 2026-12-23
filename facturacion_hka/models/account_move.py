import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import pytz

import requests

from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.tools import email_split


_logger = logging.getLogger(__name__)

#gola
class AccountMove(models.Model):
    _inherit = "account.move"

    hka_state = fields.Selection(
        [
            ("draft", "No enviado"),
            ("sent", "Enviado"),
            ("annulled", "Anulado"),
            ("error", "Con error"),
        ],
        string="Estado HKA",
        default="draft",
        copy=False,
        tracking=True,
    )
    hka_transaction_id = fields.Char(string="Transaccion HKA", copy=False)
    hka_document_number = fields.Char(string="Numero documento HKA", copy=False)
    hka_control_number = fields.Char(string="Numero control HKA", copy=False)
    hka_last_message = fields.Char(string="Mensaje HKA", copy=False)
    hka_request_json = fields.Text(string="Payload enviado", copy=False)
    hka_response_json = fields.Text(string="Respuesta HKA", copy=False)
    hka_pdf_file = fields.Binary(string="PDF HKA", attachment=True, copy=False)
    hka_pdf_filename = fields.Char(string="Nombre PDF HKA", copy=False)
    hka_reference_reason = fields.Char(string="Motivo HKA", copy=False)
    hka_email_sent = fields.Boolean(string="Correo HKA Enviado", default=False, copy=False)
    hka_annulment_reason = fields.Char(string="Motivo Anulación HKA", copy=False)
    hka_annulment_date = fields.Datetime(string="Fecha Anulación HKA", copy=False)
    hka_partner_vat = fields.Char(related="partner_id.vat", string="RIF / Cédula", readonly=True)
    hka_affected_move_id = fields.Many2one(
        "account.move",
        string="Factura Afectada",
        compute="_compute_hka_affected_move_id",
    )

    def _compute_hka_affected_move_id(self):
        for move in self:
            move.hka_affected_move_id = move._hka_get_reference_move() or False

    def _hka_control_field_name(self):
        """Campo de Odoo donde se guarda el Nro. de Control fiscal (v18: nro_ctrl de l10n_ve_full;
        en la versión 16 de Disprocar era 'correlative')."""
        for fname in ("nro_ctrl", "correlative"):
            if fname in self._fields:
                return fname
        return False

    def _hka_format_amount(self, value):
        return "%.2f" % (value or 0.0)

    def _hka_format_date(self, value):
        date_value = fields.Date.to_date(value) if value else fields.Date.context_today(self)
        return date_value.strftime("%d/%m/%Y")

    def _hka_add_days(self, value, days):
        date_value = fields.Date.to_date(value) if value else fields.Date.context_today(self)
        return date_value + timedelta(days=days)

    def _hka_format_time(self):
        now_utc = fields.Datetime.now()
        now_local = fields.Datetime.context_timestamp(self, now_utc)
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
        number = re.sub(r"\D", "", self.name or "")
        if not number:
            number = str(self.id)

        # Eliminar el primer cero solo si la longitud excede los 7 digitos que requiere Odoo
        while len(number) > 7 and number.startswith("0"):
            number = number[1:]

        return number[:19]

    def _hka_get_document_kind(self):
        self.ensure_one()
        if self.move_type == "out_refund":
            return "credit_note"
        if self.move_type == "out_invoice" and getattr(self, "debit_origin_id", False):
            return "debit_note"
        return "invoice"

    def _hka_get_reference_move(self, document_kind=None):
        self.ensure_one()
        document_kind = document_kind or self._hka_get_document_kind()
        reference_move = getattr(self, "hka_reference_move_id", False)
        if reference_move:
            return reference_move
        if document_kind == "credit_note":
            return getattr(self, "reversed_entry_id", False)
        if document_kind == "debit_note":
            return getattr(self, "debit_origin_id", False)
        return False

    def _hka_get_document_type_code(self, document_kind=None):
        self.ensure_one()
        document_kind = document_kind or self._hka_get_document_kind()
        return {
            "invoice": "01",
            "debit_note": "03",
            "credit_note": "02",
        }.get(document_kind, "01")

    def _hka_prepare_payload(self, document_kind=None):
        self.ensure_one()
        partner = self.partner_id.commercial_partner_id
        id_type, id_number = self._hka_partner_identification(partner)
        document_kind = document_kind or self._hka_get_document_kind()
        document_type_code = self._hka_get_document_type_code(document_kind)

        lines = self.invoice_line_ids.filtered(lambda l: l.display_type == 'product' or not l.display_type)
        if not lines:
            raise UserError(_("La factura no tiene lineas para emitir en HKA."))

        reference_move = self._hka_get_reference_move(document_kind)
        if document_kind in ("debit_note", "credit_note") and not reference_move:
            raise UserError(_("Debes indicar la factura afectada para emitir la nota HKA."))

        def _hka_get_tax_rate(line):
            rates = []
            for tax in line.tax_ids:
                if tax.amount_type == "percent" and tax.amount:
                    rates.append(tax.amount)
                elif tax.amount_type == "group":
                    for child in tax.children_tax_ids:
                        if child.amount_type == "percent" and child.amount:
                            rates.append(child.amount)
            return max(rates) if rates else 0.0

        def _hka_round(value):
            return Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        def _hka_fmt_decimal(value):
            return format(value, "0.2f")

        detail_lines = []
        total_gravado_base = Decimal("0.00")
        total_exento_base = Decimal("0.00")
        total_base = Decimal("0.00")
        total_iva = Decimal("0.00")
        total_descuento = Decimal("0.00")
        total_antes_descuento = Decimal("0.00")
        items_total_por_codigo = {"G": Decimal("0.00"), "R": Decimal("0.00"), "E": Decimal("0.00"), "X": Decimal("0.00")}
        items_iva_por_codigo = {"G": Decimal("0.00"), "R": Decimal("0.00"), "E": Decimal("0.00"), "X": Decimal("0.00")}

        # Usamos "X" para lineas sin impuesto (segun ejemplo HKA).
        for idx, line in enumerate(lines, start=1):
            tax_rate = _hka_get_tax_rate(line)

            # Asignacion explicita segun la tasa
            if tax_rate == 16.0:
                codigo_impuesto = "G"
            elif tax_rate == 8.0:
                codigo_impuesto = "R"
            elif tax_rate > 0.0:
                codigo_impuesto = "G"
            else:
                # Sin impuesto
                codigo_impuesto = "E"

            # Calculo basado estrictamente en el precio unitario, cantidad y descuento
            qty = _hka_round(line.quantity or 0.0)
            unit_price = _hka_round(line.price_unit or 0.0)

            # Descuento por linea: field 'discount' es porcentaje (ej. 5.0 para 5%)
            discount_pct = Decimal(str(getattr(line, 'discount', 0.0) or 0.0))
            descuento_unitario = _hka_round(unit_price * (discount_pct / Decimal("100")))
            descuento_total = _hka_round(descuento_unitario * qty)

            # Valor antes de descuento (unit_price * qty)
            original_line_total = _hka_round(unit_price * qty)

            # Subtotal despues de descuento
            subtotal_line = _hka_round(original_line_total - descuento_total)

            iva_line = Decimal("0.00")
            if codigo_impuesto in ("G", "R"):
                iva_line = _hka_round(subtotal_line * (Decimal(str(tax_rate)) / Decimal("100")))
                # Todos los totales del encabezado usan valor NETO (segun factura HKA exitosa)
                total_gravado_base += subtotal_line
                total_iva += iva_line
                tasa_iva_value = self._hka_format_amount(tax_rate)
            else:
                total_exento_base += subtotal_line
                tasa_iva_value = "0.00"

            # [1006] BaseImponibleImp = suma de PrecioItem (NETO, despues de descuento)
            items_total_por_codigo[codigo_impuesto] += subtotal_line
            # [1007] ValorTotalImp = suma real de ValorIVA de los items
            items_iva_por_codigo[codigo_impuesto] += iva_line

            total_base += subtotal_line
            total_descuento += descuento_total
            total_antes_descuento += original_line_total
            total_line = _hka_round(subtotal_line + iva_line)

            # Mostrar el nombre del producto, y en caso de no tener, la etiqueta.
            descripcion_prod = line.product_id.name or line.product_id.display_name or line.name or "Item"
            codigo_prod = line.product_id.default_code or ""

            detail_lines.append(
                {
                    "numeroLinea": str(idx),
                    "codigoPLU": codigo_prod,
                    "descripcion": descripcion_prod[:100],
                    "cantidad": _hka_fmt_decimal(qty),
                    "precioUnitario": _hka_fmt_decimal(unit_price),
                    "precioAntesDescuento": _hka_fmt_decimal(original_line_total),
                    "descuentoUnitario": _hka_fmt_decimal(descuento_unitario),
                    "descuentoMonto": _hka_fmt_decimal(descuento_total),
                    "precioItem": _hka_fmt_decimal(subtotal_line),
                    "codigoImpuesto": codigo_impuesto,
                    "tasaIVA": tasa_iva_value,
                    "valorIVA": _hka_fmt_decimal(iva_line),
                    "valorTotalItem": _hka_fmt_decimal(total_line),
                }
            )

        transaccion = "ODOO%s%s" % (self.id, datetime.now().strftime("%Y%m%d%H%M%S"))

        currency_name = self.currency_id.name or "VES"
        if currency_name == "VEF":
            currency_name = "VES"

        # En HKA exitosa: todos los totales son NETO. No hay descuento a nivel de encabezado.
        subtotal_total = total_base
        monto_total_con_iva = _hka_round(subtotal_total + total_iva)
        total_apagar = monto_total_con_iva

        monto_gravado_reportado = total_gravado_base
        monto_exento_reportado = total_exento_base
        # SubtotalAntesDescuento = Subtotal (ambos NETO, descuento=0 en encabezado)
        subtotal_antes_descuento_total = subtotal_total

        referencia_factura = None
        if reference_move:
            referencia_factura = {
                "serieFacturaAfectada": reference_move.company_id.hka_serie or "",
                "numeroFacturaAfectada": reference_move._hka_get_document_number(),
                "fechaFacturaAfectada": self._hka_format_date(reference_move.invoice_date),
                "montoFacturaAfectada": _hka_fmt_decimal(reference_move.amount_total),
                "comentarioFacturaAfectada": (self.hka_reference_reason or reference_move.payment_reference or reference_move.ref or "")[:150],
            }

        # Credito vs contado segun el termino de pago.
        term = self.invoice_payment_term_id
        term_lines = term.line_ids if term else self.env["account.payment.term.line"]
        # v18: account.payment.term.line usa 'nb_days' (v16 usaba 'days')
        is_credit = any(
            ((line.nb_days if "nb_days" in line._fields else line.days) or 0) > 0
            for line in term_lines
        )
        tipo_venta = "CREDITO" if is_credit else "CONTADO"
        fecha_vencimiento = self._hka_format_date(self._hka_add_days(self.invoice_date, 7))

        impuestos_subtotal = []
        for codigo, monto in items_total_por_codigo.items():
            if monto > Decimal("0.00"):
                alicuota = "00.00"
                if codigo == "G":
                    alicuota = "16.00"
                elif codigo == "R":
                    alicuota = "08.00"

                # [1007] ValorTotalImp = suma real de ValorIVA de los items (no BaseImponibleImp x tasa)
                valor_imp = items_iva_por_codigo.get(codigo, Decimal("0.00"))

                impuestos_subtotal.append({
                    "codigoTotalImp": codigo,
                    "alicuotaImp": alicuota,
                    "baseImponibleImp": _hka_fmt_decimal(monto),
                    "valorTotalImp": _hka_fmt_decimal(valor_imp),
                })

        telefono_comprador = partner.phone or partner.mobile or ""

        info_adicional = []

        # 1. Direccion de Entrega
        direccion_entrega = ""
        # Buscar en el partner_shipping_id directo de la factura (Odoo 14+)
        if self.partner_shipping_id:
            parts = [self.partner_shipping_id.street, self.partner_shipping_id.city, self.partner_shipping_id.state_id.name if self.partner_shipping_id.state_id else ""]
            direccion_entrega = ", ".join([p for p in parts if p])
            if not direccion_entrega:
                direccion_entrega = self.partner_shipping_id.name or ""

        # Fallback 1: Buscar en el Pedido de Venta asociado a traves de las lineas
        if not direccion_entrega:
            for l in self.invoice_line_ids:
                if hasattr(l, 'sale_line_ids') and l.sale_line_ids:
                    order = l.sale_line_ids.mapped('order_id')
                    if order and order[0].partner_shipping_id:
                        shp = order[0].partner_shipping_id
                        p_parts = [shp.street, shp.city, shp.state_id.name if shp.state_id else ""]
                        direccion_entrega = ", ".join([p for p in p_parts if p]) or shp.name or ""
                        break

        # Añadir código SICA al final de la dirección de entrega si está disponible
        shipping_partner = self.partner_shipping_id
        if not shipping_partner:
            for l in self.invoice_line_ids:
                if hasattr(l, 'sale_line_ids') and l.sale_line_ids:
                    order = l.sale_line_ids.mapped('order_id')
                    if order and order[0].partner_shipping_id:
                        shipping_partner = order[0].partner_shipping_id
                        break
        shp_sica = (
            (shipping_partner.sica if shipping_partner else None)
            or (shipping_partner.parent_id.sica if shipping_partner and shipping_partner.parent_id else None)
            or partner.sica
        )
        if shp_sica and direccion_entrega:
            direccion_entrega += " SICA: %s" % shp_sica

        def _add_info(campo, valor, es_contrato=False):
            if valor and str(valor).strip():
                val_str = str(valor).strip()[:255]
                info_adicional.append({
                    "campo": campo,
                    "valor": val_str,
                    "Campo": campo,
                    "Valor": val_str,
                })
                _logger.info("[HKA DIAGNOSTICO] move_id=%s InfoAdicional '%s' -> INCLUIDO (Valor: %r)", self.id, campo, val_str)
            else:
                if es_contrato:
                    _logger.warning("[HKA DIAGNOSTICO] move_id=%s Campo de contrato '%s' -> OMITIDO (valor vacío o False en factura: %r)", self.id, campo, valor)

        if direccion_entrega:
            _add_info("DireccionEntrega", direccion_entrega)

        # 2. Vendedor
        if self.invoice_user_id and self.invoice_user_id.name:
            _add_info("Vendedor", self.invoice_user_id.name)

        # 3. Termino de pago comercial
        if term and term.name:
            _add_info("Termino de Pago", term.name)

        # 4. Informacion de Contrato (partner_contract_info)
        _logger.info(
            "=== [HKA DIAGNOSTICO CONTRATO] move_id=%s (%s) ===\n"
            "  Cliente: %s (id=%s)\n"
            "  partner_requires_contract: %r\n"
            "  Valores actuales en account.move:\n"
            "    - contract_number: %r\n"
            "    - order_number: %r\n"
            "    - provider_number: %r\n"
            "    - contract_date_from: %r\n"
            "    - contract_date_to: %r\n"
            "    - contract_hes: %r\n"
            "    - contract_acta: %r\n"
            "    - narration (Observaciones): %r\n"
            "    - ref: %r",
            self.id,
            self.name,
            self.partner_id.display_name if self.partner_id else "Sin cliente",
            self.partner_id.id if self.partner_id else False,
            getattr(self, "partner_requires_contract", False),
            getattr(self, "contract_number", False),
            getattr(self, "order_number", False),
            getattr(self, "provider_number", False),
            getattr(self, "contract_date_from", False),
            getattr(self, "contract_date_to", False),
            getattr(self, "contract_hes", False),
            getattr(self, "contract_acta", False),
            getattr(self, "narration", False),
            getattr(self, "ref", False),
        )

        _add_info("Contrato", getattr(self, "contract_number", False), es_contrato=True)
        _add_info("Pedido", getattr(self, "order_number", False), es_contrato=True)
        _add_info("Proveedor", getattr(self, "provider_number", False), es_contrato=True)

        contract_date_from = getattr(self, "contract_date_from", False)
        date_from_str = False
        if contract_date_from:
            date_from_val = fields.Date.to_date(contract_date_from)
            date_from_str = date_from_val.strftime("%Y-%m-%d") if date_from_val else str(contract_date_from).strip()
        _add_info("Desde", date_from_str, es_contrato=True)

        contract_date_to = getattr(self, "contract_date_to", False)
        date_to_str = False
        if contract_date_to:
            date_to_val = fields.Date.to_date(contract_date_to)
            date_to_str = date_to_val.strftime("%Y-%m-%d") if date_to_val else str(contract_date_to).strip()
        _add_info("Hasta", date_to_str, es_contrato=True)

        _add_info("HES", getattr(self, "contract_hes", False), es_contrato=True)
        _add_info("Acta", getattr(self, "contract_acta", False), es_contrato=True)

        # 5. Observaciones
        clean_notes = ""
        if getattr(self, "narration", False):
            clean_notes = re.sub(r"<[^>]+>", "", self.narration).strip()
        if not clean_notes and getattr(self, "ref", False):
            clean_notes = str(self.ref).strip()
        if clean_notes:
            _add_info("Observaciones", clean_notes)

        # 5. Total Otra Moneda (Moneda Dual Ref.: USD / EUR / etc.) y Tasa BCV
        tasa_bcv = getattr(self, "tax_today", 0.0)
        try:
            tasa_bcv = float(tasa_bcv)
        except Exception:
            tasa_bcv = 0.0

        otra_moneda_rec = getattr(self, "currency_id_dif", False) or getattr(self.company_id, "currency_id_dif", False)
        otra_moneda_code = (otra_moneda_rec.name if otra_moneda_rec else "USD") or "USD"
        if otra_moneda_code == "VEF":
            otra_moneda_code = "VES"

        if tasa_bcv > 0:
            tc = Decimal(str(tasa_bcv))
            impuestos_subtotal_usd = []
            for codigo, monto in items_total_por_codigo.items():
                if monto > Decimal("0.00"):
                    alicuota = "00.00"
                    if codigo == "G":
                        alicuota = "16.00"
                    elif codigo == "R":
                        alicuota = "08.00"

                    monto_base_usd = _hka_round(monto / tc)
                    # [1007] ValorTotalImp en otra moneda = suma real de ValorIVA de items convertida
                    valor_imp_usd = _hka_round(items_iva_por_codigo.get(codigo, Decimal("0.00")) / tc)

                    impuestos_subtotal_usd.append({
                        "codigoTotalImp": codigo,
                        "alicuotaImp": alicuota,
                        "baseImponibleImp": _hka_fmt_decimal(monto_base_usd),
                        "valorTotalImp": _hka_fmt_decimal(valor_imp_usd),
                    })

            totales_otra_moneda = {
                "moneda": otra_moneda_code,
                "tipoCambio": _hka_fmt_decimal(tc),
                "montoGravadoTotal": _hka_fmt_decimal(_hka_round(monto_gravado_reportado / tc)),
                "montoExentoTotal": _hka_fmt_decimal(_hka_round(monto_exento_reportado / tc)),
                "subtotalAntesDescuento": _hka_fmt_decimal(_hka_round(subtotal_antes_descuento_total / tc)),
                "totalDescuento": None,
                "subtotal": _hka_fmt_decimal(_hka_round(subtotal_total / tc)),
                "totalIVA": _hka_fmt_decimal(_hka_round(total_iva / tc)),
                "montoTotalConIVA": _hka_fmt_decimal(_hka_round(monto_total_con_iva / tc)),
                "totalAPagar": _hka_fmt_decimal(_hka_round(total_apagar / tc)),
                "impuestosSubtotal": impuestos_subtotal_usd,
            }

        # Detección de cliente PDVSA Petróleo para activación de formato
        partner_full_name = ((partner.name or "") + " " + (self.partner_id.name or "")).upper()
        is_pdvsa = (
            "PDVSA" in partner_full_name
            or getattr(self, "partner_requires_contract", False)
            or bool(getattr(self, "contract_number", False))
            or bool(getattr(self, "order_number", False))
            or bool(getattr(self, "provider_number", False))
        )
        tipo_proveedor = "NR" if is_pdvsa else None

        _logger.info(
            "[HKA DIAGNOSTICO] Cliente: %r | is_pdvsa: %s | tipoProveedor: %r (Condición PDVSA Petróleo)",
            partner.name,
            is_pdvsa,
            tipo_proveedor,
        )

        identificacion_doc = {
            "tipoDocumento": document_type_code,
            "TipoDocumento": document_type_code,
            "tipoProveedor": tipo_proveedor,
            "TipoProveedor": tipo_proveedor,
            "serie": self.company_id.hka_serie or "",
            "Serie": self.company_id.hka_serie or "",
            "numeroDocumento": self._hka_get_document_number(),
            "NumeroDocumento": self._hka_get_document_number(),
            "fechaEmision": self._hka_format_date(self.invoice_date),
            "FechaEmision": self._hka_format_date(self.invoice_date),
            "fechaVencimiento": fecha_vencimiento,
            "FechaVencimiento": fecha_vencimiento,
            "horaEmision": self._hka_format_time(),
            "HoraEmision": self._hka_format_time(),
            "tipoDeVenta": tipo_venta,
            "TipoDeVenta": tipo_venta,
            "tipoDePago": term.name[:100] if term else "CONTADO",
            "TipoDePago": term.name[:100] if term else "CONTADO",
            "moneda": currency_name,
            "Moneda": currency_name,
            "transaccionId": transaccion,
            "TransaccionId": transaccion,
            **(referencia_factura or {}),
        }

        vendedor_doc = {
            "tipoIdentificacion": "V",
            "TipoIdentificacion": "V",
            "numeroIdentificacion": "0",
            "NumeroIdentificacion": "0",
            "nombre": self.invoice_user_id.name[:150],
            "Nombre": self.invoice_user_id.name[:150],
        } if self.invoice_user_id else None

        comprador_doc = {
            "tipoIdentificacion": id_type,
            "TipoIdentificacion": id_type,
            "numeroIdentificacion": id_number,
            "NumeroIdentificacion": id_number,
            "razonSocial": partner.name or "Consumidor Final",
            "RazonSocial": partner.name or "Consumidor Final",
            "direccion": "%s\nSICA: %s" % (partner.street or "Sin direccion", partner.sica or "-"),
            "Direccion": "%s\nSICA: %s" % (partner.street or "Sin direccion", partner.sica or "-"),
            "direccionEntrega": direccion_entrega[:150] if direccion_entrega else None,
            "DireccionEntrega": direccion_entrega[:150] if direccion_entrega else None,
            "pais": partner.country_id.code or "VE",
            "Pais": partner.country_id.code or "VE",
            "telefono": [telefono_comprador] if telefono_comprador else [],
            "Telefono": [telefono_comprador] if telefono_comprador else [],
        }

        totales_doc = {
            "nroItems": str(len(detail_lines) or 1),
            "NroItems": str(len(detail_lines) or 1),
            "montoGravadoTotal": _hka_fmt_decimal(monto_gravado_reportado),
            "MontoGravadoTotal": _hka_fmt_decimal(monto_gravado_reportado),
            "montoExentoTotal": _hka_fmt_decimal(monto_exento_reportado),
            "MontoExentoTotal": _hka_fmt_decimal(monto_exento_reportado),
            "subtotalAntesDescuento": _hka_fmt_decimal(subtotal_antes_descuento_total),
            "SubtotalAntesDescuento": _hka_fmt_decimal(subtotal_antes_descuento_total),
            "totalDescuento": None,
            "TotalDescuento": None,
            "subtotal": _hka_fmt_decimal(subtotal_total),
            "Subtotal": _hka_fmt_decimal(subtotal_total),
            "totalIVA": _hka_fmt_decimal(total_iva),
            "TotalIVA": _hka_fmt_decimal(total_iva),
            "montoTotalConIVA": _hka_fmt_decimal(monto_total_con_iva),
            "MontoTotalConIVA": _hka_fmt_decimal(monto_total_con_iva),
            "totalAPagar": _hka_fmt_decimal(total_apagar),
            "TotalAPagar": _hka_fmt_decimal(total_apagar),
            "impuestosSubtotal": impuestos_subtotal,
            "ImpuestosSubtotal": impuestos_subtotal,
            "formasPago": [
                {
                    "forma": "01",
                    "Forma": "01",
                    "moneda": currency_name,
                    "Moneda": currency_name,
                    "monto": _hka_fmt_decimal(total_apagar),
                    "Monto": _hka_fmt_decimal(total_apagar),
                }
            ],
            "FormasPago": [
                {
                    "forma": "01",
                    "Forma": "01",
                    "moneda": currency_name,
                    "Moneda": currency_name,
                    "monto": _hka_fmt_decimal(total_apagar),
                    "Monto": _hka_fmt_decimal(total_apagar),
                }
            ],
        }

        encabezado_dict = {
            "identificacionDocumento": identificacion_doc,
            "IdentificacionDocumento": identificacion_doc,
            "vendedor": vendedor_doc,
            "Vendedor": vendedor_doc,
            "comprador": comprador_doc,
            "Comprador": comprador_doc,
            "totales": totales_doc,
            "Totales": totales_doc,
            **({"totalesOtraMoneda": totales_otra_moneda, "TotalesOtraMoneda": totales_otra_moneda} if tasa_bcv > 0 else {})
        }

        doc_electronico = {
            "encabezado": encabezado_dict,
            "Encabezado": encabezado_dict,
            "detallesItems": detail_lines,
            "DetallesItems": detail_lines,
            "infoAdicional": info_adicional,
            "InfoAdicional": info_adicional,
            "esMinimo": False,
            "EsMinimo": False,
        }

        payload = {
            "documentoElectronico": doc_electronico,
            "DocumentoElectronico": doc_electronico,
        }


        return payload, transaccion

    def _hka_get_recipient_emails(self):
        """
        Obtiene la lista de correos electrónicos para el envío del documento HKA.
        Incluye tanto el correo del Cliente (partner_id) como el del Comercial (invoice_user_id),
        eliminando duplicados y asegurando formato limpio.
        """
        self.ensure_one()
        emails = []

        def _add_emails(raw_val):
            if not raw_val:
                return
            cleaned = email_split(raw_val.replace(";", ","))
            if not cleaned:
                for part in re.split(r"[,;]+", raw_val):
                    p = part.strip()
                    if p and "@" in p and p not in emails:
                        emails.append(p)
            else:
                for em in cleaned:
                    em_clean = em.strip()
                    if em_clean and em_clean not in emails:
                        emails.append(em_clean)

        # 1. Correo del Cliente
        if self.partner_id and self.partner_id.email:
            _add_emails(self.partner_id.email)

        # 2. Correo del Comercial / Ejecutivo
        if self.invoice_user_id:
            comercial_email = self.invoice_user_id.email or (
                self.invoice_user_id.partner_id and self.invoice_user_id.partner_id.email
            )
            if comercial_email:
                _add_emails(comercial_email)

        return emails

    def action_send_hka_debit_demo(self):
        for move in self:
            if move.move_type != "out_invoice":
                raise UserError(_("Solo se permite emitir notas de debito desde facturas de cliente."))
            if not getattr(move, "debit_origin_id", False) and not getattr(move, "hka_reference_move_id", False):
                raise UserError(_("La nota de debito requiere la factura origen (debit_origin_id)."))
        return self.action_send_hka_demo()

    def action_send_hka_demo(self):
        for move in self:
            if move.hka_state == "sent":
                raise UserError(_("Este documento ya fue emitido exitosamente a HKA."))
            if move.move_type not in ("out_invoice", "out_refund"):
                raise UserError(_("Solo se permite enviar facturas o notas de cliente."))
            if move.state != "posted":
                raise UserError(_("Primero debes publicar la factura."))

            payload, transaccion = move._hka_prepare_payload()
            request_json_str = json.dumps(payload, indent=2, ensure_ascii=False)

            endpoint = "%s/api/Emision" % (move.company_id.hka_api_url or "").rstrip("/")

            _logger.info(
                "=== [HKA EMISION REQUEST] move_id=%s (%s) ===\n"
                "  URL: %s\n"
                "  Transacción: %s",
                move.id,
                move.name,
                endpoint,
                transaccion,
            )

            try:
                _t_emision = time.monotonic()
                response = move.company_id.hka_post("api/Emision", payload)
                _logger.info("[HKA TIEMPO] move_id=%s Emision HTTP: %.2fs", move.id, time.monotonic() - _t_emision)
                response.raise_for_status()
                data = response.json()
            except requests.RequestException as exc:
                err_text = ""
                if exc.response is not None:
                    err_text = exc.response.text

                _logger.error(
                    "=== [HKA EMISION ERROR] move_id=%s (%s) ===\n"
                    "  Excepción: %s\n"
                    "  Detalle: %s",
                    move.id,
                    move.name,
                    exc,
                    err_text,
                )

                move.write(
                    {
                        "hka_request_json": request_json_str,
                        "hka_state": "error",
                        "hka_last_message": str(exc),
                        "hka_response_json": err_text,
                    }
                )
                raise UserError(_("Error al emitir en HKA:\n%s\nDetalle:\n%s") % (exc, err_text)) from exc
            except ValueError as exc:
                _logger.error("=== [HKA EMISION ERROR] move_id=%s Respuesta no JSON: %s ===", move.id, exc)
                move.write(
                    {
                        "hka_request_json": request_json_str,
                        "hka_state": "error",
                        "hka_last_message": "Respuesta no JSON",
                    }
                )
                raise UserError(_("HKA respondio un contenido no JSON.")) from exc

            code = data.get("codigo")
            result = data.get("resultado") or {}
            success = bool(result) or code in {0, 200, "0", "00", "200"}

            _logger.info(
                "=== [HKA EMISION RESPONSE] move_id=%s (%s) ===\n"
                "  HTTP Status: %s | Código: %s | Mensaje: %s",
                move.id,
                move.name,
                response.status_code,
                code,
                data.get("mensaje"),
            )

            emails = move._hka_get_recipient_emails() if success else []
            control_num = result.get("numeroControl")
            doc_num = result.get("numeroDocumento")

            move_vals = {
                "hka_request_json": request_json_str,
                "hka_response_json": json.dumps(data, indent=2, ensure_ascii=False),
                "hka_transaction_id": result.get("transaccionId") or transaccion,
                "hka_document_number": doc_num,
                "hka_control_number": control_num,
                "hka_last_message": data.get("mensaje"),
                "hka_state": "sent" if success else "error",
                "hka_email_sent": bool(success and emails),
            }
            control_field = move._hka_control_field_name()
            if success and control_num and control_field:
                move_vals[control_field] = control_num

            # 1 sola escritura consolidada en account.move
            move.write(move_vals)

            if not success:
                error_msg = data.get("mensaje", "")
                validaciones = data.get("validaciones", [])
                detalles = "\n".join(validaciones) if isinstance(validaciones, list) else str(validaciones)
                raise UserError(
                    _("HKA respondio con error: %s\n\nDetalle (Validaciones):\n%s") % (error_msg, detalles)
                )

            # Envío de correo HKA en hilo en segundo plano para no bloquear los ~2.5s al usuario
            warning_msg = ""
            if emails:
                company_rec = move.company_id
                api_url = (company_rec.hka_api_url or "").rstrip("/")
                req_timeout = company_rec.hka_timeout or 30
                token = company_rec.hka_get_token()
                mail_payload = {
                    "serie": company_rec.hka_serie or "",
                    "tipoDocumento": move._hka_get_document_type_code(),
                    "numeroDocumento": doc_num,
                    "correos": emails,
                }

                def _async_send_hka_mail(url, auth_token, body, timeout_sec, move_id):
                    try:
                        _t_m = time.monotonic()
                        resp = requests.post(
                            "%s/api/Correo/Enviar" % url,
                            headers={
                                "Authorization": "Bearer %s" % auth_token,
                                "Content-Type": "application/json",
                            },
                            json=body,
                            timeout=timeout_sec,
                        )
                        _logger.info(
                            "[HKA TIEMPO ASYNC] move_id=%s Correo HTTP (%s): %.2fs",
                            move_id,
                            resp.status_code,
                            time.monotonic() - _t_m,
                        )
                    except Exception as e:
                        _logger.warning("[HKA ASYNC MAIL ERROR] move_id=%s: %s", move_id, e)

                threading.Thread(
                    target=_async_send_hka_mail,
                    args=(api_url, token, mail_payload, req_timeout, move.id),
                    daemon=True,
                ).start()
            else:
                warning_msg = _("Ni el cliente ni el comercial tienen un correo válido registrado para enviar la factura.")

            if control_num:
                campos_enviados = [
                    item.get("Campo")
                    for item in payload.get("documentoElectronico", {}).get("InfoAdicional", [])
                    if item.get("Campo")
                ]
                tp_val = (
                    payload.get("documentoElectronico", {})
                    .get("encabezado", {})
                    .get("identificacionDocumento", {})
                    .get("TipoProveedor")
                )
                tp_note = (" | <b>Condición PDVSA (TipoProveedor):</b> %s" % tp_val) if tp_val else ""
                mail_note = (
                    (_("<br/><b>Correo HKA:</b> Enviando en segundo plano a %s") % ", ".join(emails))
                    if emails
                    else (_("<br/><b>Correo HKA:</b> No enviado (sin correos registrados)"))
                )
                move.with_context(
                    mail_notify_force_send=False,
                    mail_create_nosubscribe=True,
                ).message_post(
                    body=_(
                        "HKA Emisión Exitosa.<br/>"
                        "<b>Documento:</b> %s | <b>Control:</b> %s%s<br/>"
                        "<b>Campos InfoAdicional enviados (%d):</b> %s%s"
                    )
                    % (
                        doc_num,
                        control_num,
                        tp_note,
                        len(campos_enviados),
                        ", ".join(campos_enviados) if campos_enviados else _("Ninguno"),
                        mail_note,
                    ),
                    message_type="notification",
                    subtype_xmlid="mail.mt_note",
                )

            # Descargar automáticamente el PDF y guardarlo en la factura/nota de crédito
            move.action_download_hka_pdf()

        if len(self) == 1:
            download_action = {
                "type": "ir.actions.act_url",
                "url": "/web/content/account.move/%s/hka_pdf_file/%s?download=true" % (self.id, self.hka_pdf_filename),
                "target": "self",
            }
            if warning_msg:
                title = _("Aviso de Correo (HKA)")
                msg = warning_msg
                ntype = "warning"
            else:
                title = _("Emisión HKA Exitosa")
                msg = (_("La factura fue emitida en HKA y el correo fue enviado a los destinatarios (%s). Iniciando descarga del PDF...") % ", ".join(emails)) if emails else _("La factura fue emitida en HKA. Iniciando descarga del PDF...")
                ntype = "success"

            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": title,
                    "message": msg,
                    "type": ntype,
                    "sticky": False,
                    "next": download_action,
                }
            }

        return True

    def action_resend_hka_email(self):
        for move in self:
            if move.hka_state != "sent" or not move.hka_document_number:
                raise UserError(_("La factura debe estar emitida exitosamente en HKA para enviar el correo."))

            emails = move._hka_get_recipient_emails()
            if not emails:
                raise UserError(_("Ni el cliente ni el comercial tienen un correo válido registrado."))

            token = move.company_id.hka_get_token()
            headers = {
                "Authorization": "Bearer %s" % token,
                "Content-Type": "application/json",
            }
            mail_endpoint = "%s/api/Correo/Enviar" % move.company_id.hka_api_url.rstrip("/")
            mail_payload = {
                "serie": move.company_id.hka_serie or "",
                "tipoDocumento": move._hka_get_document_type_code(),
                "numeroDocumento": move.hka_document_number,
                "correos": emails
            }
            try:
                mail_resp = requests.post(
                    mail_endpoint,
                    headers=headers,
                    json=mail_payload,
                    timeout=move.company_id.hka_timeout or 30,
                )
                if mail_resp.status_code == 200:
                    move.hka_email_sent = True
                    move.message_post(body=_("HKA: Correo electrónico reenviado exitosamente a través del servicio de HKA a las direcciones: %s") % ", ".join(emails))
                    return {
                        "type": "ir.actions.client",
                        "tag": "display_notification",
                        "params": {
                            "title": _("Reenvío de Correo (HKA)"),
                            "message": _("Correo reenviado exitosamente a: %s") % ", ".join(emails),
                            "type": "success",
                            "sticky": False,
                        }
                    }
                else:
                    raise UserError(_("HKA devolvió un error al intentar enviar el correo (HTTP %s): %s") % (mail_resp.status_code, mail_resp.text))
            except Exception as exc:
                raise UserError(_("Ocurrió un error excepcional al intentar reenviar el correo vía HKA: %s") % exc)

    def action_download_hka_pdf(self):
        for move in self:
            if move.hka_state != "sent" or not move.hka_document_number:
                raise UserError(_("La factura debe estar emitida exitosamente en HKA para descargar su PDF."))

            endpoint = "%s/api/DescargaArchivo" % (move.company_id.hka_api_url or "").rstrip("/")
            payload = {
                "serie": move.company_id.hka_serie or "",
                "numeroDocumento": move.hka_document_number,
                "tipoDocumento": move._hka_get_document_type_code(),
                "tipoArchivo": "PDF",
            }

            _logger.info(
                "=== [HKA DESCARGA PDF REQUEST] move_id=%s (%s) ===\n"
                "  URL: %s\n"
                "  Payload: %s",
                move.id,
                move.name,
                endpoint,
                json.dumps(payload, ensure_ascii=False),
            )

            try:
                response = move.company_id.hka_post("api/DescargaArchivo", payload)
                response.raise_for_status()
                data = response.json()
            except requests.RequestException as exc:
                err_text = exc.response.text if exc.response is not None else str(exc)
                _logger.error("=== [HKA DESCARGA PDF ERROR] move_id=%s: %s ===", move.id, err_text)
                raise UserError(_("Error de red al intentar descargar PDF desde HKA:\n%s") % err_text)
            except ValueError:
                _logger.error("=== [HKA DESCARGA PDF ERROR] move_id=%s Respuesta no JSON ===", move.id)
                raise UserError(_("HKA respondio un contenido no JSON al intentar descargar el PDF."))

            pdf_base64 = data.get("archivo")
            _logger.info(
                "=== [HKA DESCARGA PDF RESPONSE] move_id=%s (%s) ===\n"
                "  HTTP Status: %s\n"
                "  Respuesta keys: %s\n"
                "  Mensaje HKA: %s\n"
                "  Archivo recibido: %s (longitud base64: %d)",
                move.id,
                move.name,
                response.status_code,
                list(data.keys()),
                data.get("mensaje"),
                bool(pdf_base64),
                len(pdf_base64 or "") if pdf_base64 else 0,
            )
            if pdf_base64:
                move.write({
                    "hka_pdf_file": pdf_base64,
                    "hka_pdf_filename": "HKA_%s.pdf" % move.hka_document_number,
                })
            else:
                error_msg = data.get("mensaje", "No se encontró el archivo PDF en la respuesta.")
                raise UserError(_("HKA no devolvió el archivo PDF.\nDetalle: %s") % error_msg)

    def action_send_hka_wh_iva_from_move(self):
        for move in self:
            if not getattr(move, 'wh_iva_id', False):
                raise UserError(_("La factura no tiene una retención de IVA asociada."))
            return move.wh_iva_id.action_send_hka_wh_iva()

    def action_send_hka_wh_islr_from_move(self):
        for move in self:
            if not getattr(move, 'islr_wh_doc_id', False):
                raise UserError(_("La factura no tiene una retención de ISLR asociada."))
            return move.islr_wh_doc_id.action_send_hka_wh_islr()

    def action_print_hka_pdf(self):
        """Descarga (si hace falta) y abre/imprime el PDF fiscal de HKA."""
        self.ensure_one()
        if self.hka_state not in ("sent", "annulled") or not self.hka_document_number:
            raise UserError(_("El documento debe estar emitido en HKA para imprimir su PDF."))
        if not self.hka_pdf_file:
            self.action_download_hka_pdf()
        filename = self.hka_pdf_filename or ("HKA_%s.pdf" % self.hka_document_number)
        return {
            "type": "ir.actions.act_url",
            "url": "/web/content/account.move/%s/hka_pdf_file/%s?download=true" % (self.id, filename),
            "target": "self",
        }

    def action_open_account_move(self):
        """Atajo para abrir el documento en su vista contable estándar."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.name or _("Factura"),
            "res_model": "account.move",
            "res_id": self.id,
            "view_mode": "form",
            "view_id": self.env.ref("account.view_move_form").id,
            "target": "current",
        }

    def action_open_annulment_wizard(self):
        """Abre el asistente de anulación en HKA (/api/Anular)."""
        self.ensure_one()
        if self.hka_state != "sent" or not self.hka_document_number:
            raise UserError(_("Solo se pueden anular documentos que estén en estado Enviado en HKA."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Anular Documento en HKA"),
            "res_model": "hka.annulment.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_move_id": self.id,
                "default_serie": self.company_id.hka_serie or "",
                "default_tipo_documento": self._hka_get_document_type_code(),
                "default_numero_documento": self.hka_document_number,
            },
        }

    def action_annul_hka_document(self, reason, fecha_anulacion=None, hora_anulacion=None, serie=None, numero_documento=None):
        """Llama a POST /api/Anular para anular el documento electrónico en HKA."""
        self.ensure_one()
        doc_number = numero_documento or self.hka_document_number
        if self.hka_state != "sent" or not doc_number:
            raise UserError(_("El documento debe estar emitido (Enviado) en HKA para poder anularlo."))
        if not reason:
            raise UserError(_("Debe indicar un motivo de anulación."))

        payload = {
            "serie": (self.company_id.hka_serie or "") if serie is None else (serie or ""),
            "tipoDocumento": self._hka_get_document_type_code(),
            "numeroDocumento": doc_number,
            "motivoAnulacion": reason,
        }
        if fecha_anulacion:
            payload["fechaAnulacion"] = fecha_anulacion
        if hora_anulacion:
            payload["horaAnulacion"] = hora_anulacion

        data = self.company_id.hka_call_endpoint("POST", "api/Anular", payload=payload)
        code = data.get("codigo")
        if code not in {0, 200, "0", "00", "200", None}:
            validaciones = data.get("validaciones") or []
            val_text = "\n".join(str(v) for v in validaciones) if isinstance(validaciones, list) else str(validaciones)
            detail = data.get("mensaje") or json.dumps(data, ensure_ascii=False)
            if val_text:
                detail = "%s\nValidaciones:\n%s" % (detail, val_text)
            raise UserError(_("HKA rechazó la anulación (código %s): %s") % (code, detail))

        self.write({
            "hka_state": "annulled",
            "hka_annulment_reason": reason,
            "hka_annulment_date": fields.Datetime.now(),
            "hka_last_message": data.get("mensaje") or _("Documento anulado en HKA."),
            "hka_response_json": json.dumps(data, indent=2, ensure_ascii=False),
        })
        self.message_post(
            body=_("<b>HKA Anulación Exitosa</b><br/>Motivo: %s<br/>Mensaje: %s")
            % (reason, data.get("mensaje") or "OK")
        )
        return data

    def action_check_hka_status(self):
        """Consulta el estado del documento en HKA vía POST /api/EstadoDocumento."""
        self.ensure_one()
        if not self.hka_document_number and not self.hka_transaction_id:
            raise UserError(_("El documento no tiene Número de Documento ni Transacción HKA."))
        payload = {
            "serie": self.company_id.hka_serie or "",
            "tipoDocumento": self._hka_get_document_type_code(),
            "numeroDocumento": self.hka_document_number or "",
            "transaccionId": self.hka_transaction_id or "",
        }
        data = self.company_id.hka_call_endpoint("POST", "api/EstadoDocumento", payload=payload)
        estado = data.get("estado") or data.get("mensaje") or _("Consultado")
        self.write({
            "hka_last_message": "%s: %s" % (_("Estado HKA"), estado),
            "hka_response_json": json.dumps(data, indent=2, ensure_ascii=False),
        })
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Estado HKA (%s)") % (self.hka_document_number or self.name),
                "message": "%s - %s" % (data.get("estado") or "", data.get("mensaje") or ""),
                "type": "info",
                "sticky": False,
            },
        }

    def action_track_hka_email(self):
        """Consulta el rastreo de correo del documento vía POST /api/Correo/Rastreo."""
        self.ensure_one()
        if not self.hka_document_number:
            raise UserError(_("El documento no tiene Número de Documento HKA."))
        payload = {
            "serie": self.company_id.hka_serie or "",
            "tipoDocumento": self._hka_get_document_type_code(),
            "numeroDocumento": self.hka_document_number,
        }
        data = self.company_id.hka_call_endpoint("POST", "api/Correo/Rastreo", payload=payload)
        self.write({"hka_response_json": json.dumps(data, indent=2, ensure_ascii=False)})
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Rastreo Correo HKA"),
                "message": data.get("mensaje") or json.dumps(data, ensure_ascii=False),
                "type": "info",
                "sticky": False,
            },
        }