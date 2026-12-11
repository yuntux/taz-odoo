from odoo import fields, models


class AccountPaymentMethodLine(models.Model):
    _inherit = 'account.payment.method.line'

    sage_mode_paiement = fields.Char(
        string="Sage - Settlement mode",
        help="Value of the Sage field 'modePaiement' (e.g. 'VIR', 'LCR', 'CHQ', 'PREL') sent on "
             "the collective line of a piece using this payment method. Optional -- if empty, "
             "'modePaiement' is simply not sent.",
    )
