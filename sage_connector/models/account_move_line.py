from odoo import _, models
from odoo.exceptions import UserError


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    def unlink(self):
        blocked = self.filtered(lambda l: l.move_id._sage_is_locked())
        if blocked:
            raise UserError(_(
                "Cannot delete a line of a piece already sent to Sage: %(names)s. The piece must "
                "be reversed instead of modifying its lines.",
                names=", ".join(blocked.mapped('move_id.name')),
            ))
        return super().unlink()
