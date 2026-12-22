from odoo import models, fields, api, _
from odoo.exceptions import UserError

class AccountMoveReversalInherit(models.TransientModel):
    _inherit = 'account.move.reversal'

    @api.model
    def fields_get(self, allfields=None, attributes=None):
        res = super().fields_get(allfields, attributes)
        refund_method_def = res.get('refund_method')
        if refund_method_def and 'selection' in refund_method_def:
            original_selection = refund_method_def['selection']
            filtered_selection = [opt for opt in original_selection if opt[0] != 'modify']
            refund_method_def['selection'] = filtered_selection
        return res