# -*- coding: utf-8 -*-

import base64
import json
import logging
import re

import requests

from odoo import _, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class AccountMoveHkaSync(models.Model):
    _inherit = "account.move"

    def _hka_safe_write_pdf_attachment(self, pdf_base64, filename):
        """
        Guarda de forma segura el archivo PDF en hka_pdf_file protegiendo la
        transacción fiscal mediante savepoint.
        Si el filestore de Odoo reporta colisión de SHA-1 ('El archivo adjunto
        choca con un archivo existente') por un archivo previo corrupto en disco,
        añade un salto de línea inocuo al final del flujo PDF para generar un
        hash SHA-1 limpio sin alterar la validez ni el contenido del documento.
        """
        self.ensure_one()
        if not pdf_base64:
            return False

        clean_b64 = pdf_base64.strip() if isinstance(pdf_base64, str) else pdf_base64

        try:
            with self.env.cr.savepoint():
                self.write({
                    "hka_pdf_file": clean_b64,
                    "hka_pdf_filename": filename,
                })
            return True
        except Exception as first_exc:
            _logger.warning(
                "[HKA PDF] Colisión o fallo inicial al adjuntar PDF en move_id=%s (%s): %s. "
                "Intentando escritura con hash SHA-1 alternativo en savepoint.",
                self.id,
                self.name,
                first_exc,
            )

        # Fallback contra archivo corrupto en filestore con el mismo SHA-1
        try:
            raw_bytes = base64.b64decode(clean_b64)
            alt_b64 = base64.b64encode(raw_bytes + b"\n").decode("ascii")
            with self.env.cr.savepoint():
                self.write({
                    "hka_pdf_file": alt_b64,
                    "hka_pdf_filename": filename,
                })
            _logger.info(
                "[HKA PDF] PDF guardado exitosamente con hash alternativo para move_id=%s (%s).",
                self.id,
                self.name,
            )
            return True
        except Exception as second_exc:
            _logger.error(
                "[HKA PDF] No fue posible adjuntar el PDF en el filestore para move_id=%s (%s): %s. "
                "Se preserva la emisión fiscal para no afectar el correlativo.",
                self.id,
                self.name,
                second_exc,
            )
            try:
                with self.env.cr.savepoint():
                    self.message_post(
                        body=_(
                            "HKA: El documento fue emitido/sincronizado fiscalmente, pero no se pudo "
                            "almacenar el archivo PDF adjunto en el servidor (%s). "
                            "Puede descargarlo nuevamente desde HKA."
                        ) % second_exc
                    )
            except Exception:
                _logger.exception("No se pudo registrar mensaje en chatter tras fallo de PDF HKA.")
            return False

    def _hka_extract_control_number_from_hka(self, token, headers, doc_number, doc_type_code, response_data=None):
        """
        Intenta recuperar el número de control fiscal asignado por HKA para un
        documento ya emitido consultando la respuesta previa, el XML en HKA o
        los campos existentes del documento.
        """
        self.ensure_one()

        # 1. Revisar si ya viene en response_data
        if isinstance(response_data, dict):
            result = response_data.get("resultado") or {}
            ctrl = (
                result.get("numeroControl")
                or result.get("NumeroControl")
                or response_data.get("numeroControl")
                or response_data.get("NumeroControl")
            )
            if ctrl:
                return str(ctrl).strip()

            raw_text = json.dumps(response_data, ensure_ascii=False)
            match = re.search(r"\b(\d{2}-\d{6,12})\b", raw_text)
            if match:
                return match.group(1)

        # 2. Intentar consultar el archivo XML del documento emitido en HKA
        endpoint = "%s/api/DescargaArchivo" % self.company_id.hka_api_url.rstrip("/")
        xml_payload = {
            "serie": self.company_id.hka_serie or "",
            "numeroDocumento": doc_number,
            "tipoDocumento": doc_type_code,
            "tipoArchivo": "XML",
        }
        try:
            resp = requests.post(
                endpoint,
                headers=headers,
                json=xml_payload,
                timeout=self.company_id.hka_timeout or 30,
            )
            if resp.status_code == 200:
                xml_data = resp.json()
                xml_b64 = xml_data.get("archivo")
                if xml_b64:
                    xml_text = base64.b64decode(xml_b64).decode("utf-8", errors="ignore")
                    tag_match = re.search(
                        r"<(?:numeroControl|NumeroControl)>\s*([^<\s]+)\s*</(?:numeroControl|NumeroControl)>",
                        xml_text,
                    )
                    if tag_match:
                        return tag_match.group(1).strip()
                    ctrl_match = re.search(r"\b(\d{2}-\d{6,12})\b", xml_text)
                    if ctrl_match:
                        return ctrl_match.group(1)
        except Exception as exc:
            _logger.info(
                "[HKA SYNC] No se pudo extraer numeroControl desde XML para move_id=%s (%s): %s",
                self.id,
                doc_number,
                exc,
            )

        # 3. Fallback a los valores ya presentes en el documento en Odoo
        control_field = self._hka_control_field_name()
        return self.hka_control_number or (getattr(self, control_field, False) if control_field else False) or False

    def _hka_try_recover_existing_emission(self, token, headers, transaccion, error_context="", response_data=None):
        """
        Verifica en The Factory HKA si el documento actual (misma serie, tipoDocumento
        y numeroDocumento) ya se encuentra emitido en HKA (por ejemplo, cuando un
        intento previo emitió el documento pero hizo rollback al guardar el PDF).
        Si existe en HKA, sincroniza su estado como 'sent' sin consumir ni alterar
        el correlativo.
        """
        self.ensure_one()
        doc_number = self._hka_get_document_number()
        doc_type_code = self._hka_get_document_type_code()
        serie = self.company_id.hka_serie or ""
        endpoint = "%s/api/DescargaArchivo" % self.company_id.hka_api_url.rstrip("/")

        pdf_payload = {
            "serie": serie,
            "numeroDocumento": doc_number,
            "tipoDocumento": doc_type_code,
            "tipoArchivo": "PDF",
        }

        _logger.info(
            "=== [HKA SYNC VERIFICACION EXISTENCIA] move_id=%s (%s) ===\n"
            "  Verificando si el documento %s (tipo %s, serie %r) ya existe en HKA...",
            self.id,
            self.name,
            doc_number,
            doc_type_code,
            serie,
        )

        try:
            response = requests.post(
                endpoint,
                headers=headers,
                json=pdf_payload,
                timeout=self.company_id.hka_timeout or 30,
            )
            if response.status_code != 200:
                return False
            data = response.json()
        except Exception as exc:
            _logger.info(
                "[HKA SYNC] No se pudo verificar existencia previa en HKA para move_id=%s (%s): %s",
                self.id,
                doc_number,
                exc,
            )
            return False

        pdf_base64 = data.get("archivo")
        code = data.get("codigo")
        if not pdf_base64 and code not in {0, 200, "0", "00", "200"}:
            return False

        if not pdf_base64:
            return False

        # El documento YA existe emitido en HKA con este mismo correlativo
        control_number = self._hka_extract_control_number_from_hka(
            token=token,
            headers=headers,
            doc_number=doc_number,
            doc_type_code=doc_type_code,
            response_data=response_data,
        )

        sync_vals = {
            "hka_state": "sent",
            "hka_document_number": doc_number,
            "hka_transaction_id": self.hka_transaction_id or transaccion,
            "hka_last_message": _("Documento sincronizado con emisión previa existente en HKA."),
            "hka_response_json": json.dumps(
                response_data or data,
                indent=2,
                ensure_ascii=False,
            ),
        }
        if control_number:
            sync_vals["hka_control_number"] = control_number
            control_field = self._hka_control_field_name()
            if control_field:
                sync_vals[control_field] = control_number

        self.write(sync_vals)

        filename = "HKA_%s.pdf" % doc_number
        self._hka_safe_write_pdf_attachment(pdf_base64, filename)

        self.message_post(
            body=_(
                "HKA Sincronización Exitosa (Documento previamente emitido en HKA).<br/>"
                "<b>Documento:</b> %s | <b>Control:</b> %s<br/>"
                "Se recuperó y vinculó la emisión existente en The Factory HKA conservando el correlativo original."
            ) % (
                doc_number,
                control_number or _("Pendiente de consulta en portal HKA"),
            )
        )

        _logger.info(
            "=== [HKA SYNC RECUPERADO] move_id=%s (%s) ===\n"
            "  Documento %s sincronizado exitosamente con HKA (Control: %s).",
            self.id,
            self.name,
            doc_number,
            control_number,
        )
        return True

