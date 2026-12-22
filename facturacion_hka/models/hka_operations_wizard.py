# -*- coding: utf-8 -*-

import json

from odoo import _, fields, models
from odoo.exceptions import UserError

from .hka_annulment_wizard import HKA_DOC_TYPES


class HkaOperationsWizard(models.TransientModel):
    _name = "hka.operations.wizard"
    _description = "Consola de Operaciones y Endpoints HKA"

    company_id = fields.Many2one(
        "res.company",
        string="Compañía",
        default=lambda self: self.env.company,
        required=True,
    )
    operation_group = fields.Selection(
        [
            ("documents", "Documentos y Consultas"),
            ("numerations", "Numeraciones y Asignaciones"),
            ("relations", "Relación de Documentos"),
            ("retentions", "Retenciones IVA / ISLR"),
            ("mail", "Correo y Rastreo"),
            ("batch", "Facturación por Lotes"),
            ("special", "Emisiones Especiales (ARC / DNF)"),
        ],
        string="Categoría",
        default="documents",
        required=True,
    )

    # Campos comunes de documento
    serie = fields.Char(string="Serie", default=lambda self: self.env.company.hka_serie or "")
    tipo_documento = fields.Selection(HKA_DOC_TYPES, string="Tipo Documento", default="01")
    numero_documento = fields.Char(string="Número Documento")
    numero_control = fields.Char(string="Número Control")
    transaccion_id = fields.Char(string="Transacción ID")
    tipo_archivo = fields.Selection([("PDF", "PDF"), ("XML", "XML")], string="Tipo Archivo", default="PDF")

    # Rango de fechas / paginación
    fecha_inicio = fields.Date(string="Fecha Inicio", default=fields.Date.context_today)
    fecha_fin = fields.Date(string="Fecha Fin", default=fields.Date.context_today)
    num_pagina = fields.Integer(string="Página", default=1)
    cantidad = fields.Integer(string="Cantidad por Página", default=20)
    prefix = fields.Char(string="Prefijo")
    numero_doc_inicio = fields.Char(string="Nro. Doc Inicio")
    numero_doc_fin = fields.Char(string="Nro. Doc Fin")

    # Correo / Orden
    correos = fields.Char(string="Correos (separados por coma)")
    orden = fields.Char(string="Número de Orden")

    # Retenciones / Relaciones
    total_retencion = fields.Float(string="Total Retención")
    comentario = fields.Char(string="Comentario")

    # Lotes
    nombre_lote = fields.Char(string="Nombre Lote / Archivo")
    archivo_base64 = fields.Binary(string="Archivo (.zip Base64)")

    # Payload JSON flexible para DTOs complejos (AsignarNumeraciones, Relacionados, ISLR, Lotes JSON, ARC, DNF)
    custom_json = fields.Text(
        string="Payload JSON (Avanzado)",
        help="Usado para endpoints con listas o estructuras complejas según Swagger.",
    )

    # Salida / Descarga
    response_json = fields.Text(string="Respuesta HKA (JSON)", readonly=True)
    downloaded_file = fields.Binary(string="Archivo Descargado", readonly=True)
    downloaded_filename = fields.Char(string="Nombre Archivo", readonly=True)

    def _fmt_date(self, d):
        return d.strftime("%d/%m/%Y") if d else ""

    def _parse_custom_json(self, default=None):
        if not self.custom_json or not self.custom_json.strip():
            return default if default is not None else {}
        try:
            return json.loads(self.custom_json)
        except ValueError as exc:
            raise UserError(_("El Payload JSON no es válido: %s") % exc) from exc

    def _return_self(self, data):
        self.response_json = json.dumps(data, indent=2, ensure_ascii=False)
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "current",
        }

    # --- DOCUMENTOS Y CONSULTAS ---
    def action_estado_documento(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
            "transaccionId": self.transaccion_id or "",
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/EstadoDocumento", payload=payload))

    def action_ultimo_documento(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/UltimoDocumento", payload=payload))

    def action_descarga_archivo(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
            "tipoArchivo": self.tipo_archivo or "PDF",
        }
        data = self.company_id.hka_call_endpoint("POST", "api/DescargaArchivo", payload=payload)
        if data.get("archivo"):
            ext = (self.tipo_archivo or "PDF").lower()
            self.downloaded_file = data["archivo"]
            self.downloaded_filename = "HKA_%s.%s" % (self.numero_documento or "doc", ext)
        return self._return_self(data)

    def action_listado_documentos_anulados(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "fechaInicio": self._fmt_date(self.fecha_inicio),
            "fechaFin": self._fmt_date(self.fecha_fin),
            "numPagina": self.num_pagina or 1,
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/ListadoDocumentos", payload=payload))

    # --- NUMERACIONES ---
    def action_consulta_numeraciones(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "prefix": self.prefix or "",
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/ConsultaNumeraciones", payload=payload))

    def action_asignar_numeraciones(self):
        self.ensure_one()
        payload = self._parse_custom_json(default={"detalleAsignacion": []})
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/AsignarNumeraciones", payload=payload))

    def action_consulta_reservaciones(self):
        self.ensure_one()
        payload = {
            "tipoDocumento": self.tipo_documento or "01",
            "serie": self.serie or "",
            "pagina": self.num_pagina or 1,
            "cantidad": self.cantidad or 20,
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/ConsultaReservaciones", payload=payload))

    def action_listado_asignaciones(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumentoInicio": self.numero_doc_inicio or "",
            "numeroDocumentoFin": self.numero_doc_fin or "",
            "fechaInicio": self._fmt_date(self.fecha_inicio),
            "fechaFin": self._fmt_date(self.fecha_fin),
            "numPagina": self.num_pagina or 1,
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/ListadoAsignaciones", payload=payload))

    # --- RELACIONAR DOCUMENTOS ---
    def action_get_relacion(self):
        self.ensure_one()
        params = {
            "Serie": self.serie or "",
            "TipoDocumento": self.tipo_documento or "01",
            "NumeroDocumento": self.numero_documento or "",
        }
        return self._return_self(self.company_id.hka_call_endpoint("GET", "api/Documentos/Relacionar", params=params))

    def action_post_relacion(self):
        self.ensure_one()
        extra = self._parse_custom_json(default={})
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
            "relacionados": extra.get("relacionados", []),
            "comentario": self.comentario or extra.get("comentario", ""),
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/Documentos/Relacionar", payload=payload))

    def action_delete_relacion(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
        }
        return self._return_self(self.company_id.hka_call_endpoint("DELETE", "api/Documentos/Relacionar", payload=payload))

    # --- RETENCIONES IVA / ISLR ---
    def action_get_retencion_iva(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
            "numeroControl": self.numero_control or "",
        }
        return self._return_self(self.company_id.hka_call_endpoint("GET", "api/AplicarRetencion", payload=payload))

    def action_post_retencion_iva(self):
        self.ensure_one()
        move_model = self.env["account.move"]
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
            "numeroControl": self.numero_control or "",
            "totalRetencion": self.total_retencion,
            "fechaAplicacion": self._fmt_date(fields.Date.context_today(self)),
            "horaAplicacion": move_model._hka_format_time(),
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/AplicarRetencion", payload=payload))

    def action_delete_retencion_iva(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
            "numeroControl": self.numero_control or "",
        }
        return self._return_self(self.company_id.hka_call_endpoint("DELETE", "api/AplicarRetencion", payload=payload))

    def action_get_retencion_islr(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
            "numeroControl": self.numero_control or "",
        }
        return self._return_self(self.company_id.hka_call_endpoint("GET", "api/AplicarRetencionISLR", payload=payload))

    def action_post_retencion_islr(self):
        self.ensure_one()
        move_model = self.env["account.move"]
        extra = self._parse_custom_json(default={})
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
            "numeroControl": self.numero_control or "",
            "detallesRetencionISLR": extra.get("detallesRetencionISLR", []),
            "fechaAplicacion": self._fmt_date(fields.Date.context_today(self)),
            "horaAplicacion": move_model._hka_format_time(),
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/AplicarRetencionISLR", payload=payload))

    def action_delete_retencion_islr(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
            "numeroControl": self.numero_control or "",
        }
        return self._return_self(self.company_id.hka_call_endpoint("DELETE", "api/AplicarRetencionISLR", payload=payload))

    # --- CORREO Y ÓRDENES ---
    def _email_list(self):
        return [e.strip() for e in (self.correos or "").split(",") if e.strip()]

    def action_correo_enviar(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
            "correos": self._email_list(),
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/Correo/Enviar", payload=payload))

    def action_correo_rastreo(self):
        self.ensure_one()
        payload = {
            "serie": self.serie or "",
            "tipoDocumento": self.tipo_documento or "01",
            "numeroDocumento": self.numero_documento or "",
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/Correo/Rastreo", payload=payload))

    def action_correo_envia_orden(self):
        self.ensure_one()
        payload = {
            "orden": self.orden or "",
            "correos": self._email_list(),
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/Correo/EnviaOrden", payload=payload))

    def action_correo_rastreo_orden(self):
        self.ensure_one()
        payload = {"orden": self.orden or ""}
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/Correo/RastreoOrden", payload=payload))

    # --- LOTES ---
    def action_facturacion_lote_enviar(self):
        self.ensure_one()
        payload = self._parse_custom_json(default={})
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/FacturacionLote/Enviar", payload=payload))

    def action_facturacion_lote_estado(self):
        self.ensure_one()
        params = {"NombreLote": self.nombre_lote or ""}
        return self._return_self(self.company_id.hka_call_endpoint("GET", "api/FacturacionLote/Estado", params=params))

    def action_subir_lote(self):
        self.ensure_one()
        b64 = self.archivo_base64.decode("ascii") if isinstance(self.archivo_base64, bytes) else (self.archivo_base64 or "")
        payload = {
            "nombreArchivo": self.nombre_lote or "",
            "archivoBase64": b64,
        }
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/SubirLote", payload=payload))

    def action_estado_lote(self):
        self.ensure_one()
        payload = {"nombreArchivo": self.nombre_lote or ""}
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/EstadoLote", payload=payload))

    def action_resultado_lote(self):
        self.ensure_one()
        payload = {"nombreArchivo": self.nombre_lote or ""}
        data = self.company_id.hka_call_endpoint("POST", "api/ResultadoLote", payload=payload)
        if data.get("archivo"):
            self.downloaded_file = data["archivo"]
            self.downloaded_filename = "%s_resultado.csv" % (self.nombre_lote or "lote")
        return self._return_self(data)

    # --- EMISIONES ESPECIALES ---
    def action_emision_arc(self):
        self.ensure_one()
        payload = self._parse_custom_json(default={"documentoElectronico": {}})
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/EmisionARC", payload=payload))

    def action_emision_dnf(self):
        self.ensure_one()
        payload = self._parse_custom_json(default={"documentoElectronico": {}})
        return self._return_self(self.company_id.hka_call_endpoint("POST", "api/EmisionDNF/constanciaRecepcion", payload=payload))
