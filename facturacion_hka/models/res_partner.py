from odoo import fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    # En Disprocar (v16) este campo lo aporta l10n_ve_full; aqui se garantiza su
    # existencia porque el payload HKA lo usa en direcciones (SICA).
    sica = fields.Char(
        string="Código SICA",
        help="Código del Sistema Integral de Control Agroalimentario",
    )
