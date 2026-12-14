from odoo import _, api, fields, models
from odoo.exceptions import UserError

# Odoo fields required before a third party can be created on Sage -- besides helping the future
# search cascade too, sending them empty would create an incomplete Sage record. `vat` is not
# part of it: some companies legitimately have no EU VAT number.
_SAGE_CREATE_REQUIRED_FIELDS = [
    ('siret', "SIRET"),
    ('siren', "SIREN"),
]


class SagePartnerResolveWizard(models.TransientModel):
    """A single role (client or vendor) of a single third party, triggered when the search
    cascade (`res.partner._sage_resolve_role`) can't conclude on its own: either several
    candidates were found (`mode='choose'`), or none (`mode='create'`).
    """
    _name = 'sage.partner.resolve.wizard'
    _description = "Resolving a third party on Sage"

    partner_id = fields.Many2one('res.partner', required=True, readonly=True)
    role = fields.Selection([
        ('client', 'Client'),
        ('vendor', 'Vendor'),
    ], required=True, readonly=True)
    mode = fields.Selection([
        ('choose', 'Choose a candidate'),
        ('create', 'Create a new third party'),
    ], required=True, readonly=True)
    candidate_ids = fields.One2many(
        'sage.partner.resolve.wizard.candidate', 'wizard_id', readonly=True,
        string="Third parties found on Sage",
    )
    selected_candidate_id = fields.Many2one(
        'sage.partner.resolve.wizard.candidate', string="Link this existing third party",
        domain="[('wizard_id', '=', id)]",
    )
    new_code = fields.Char(string="New third party code")
    # Empty = nothing missing = can validate -- a separate boolean would be entirely derivable
    # from this field (`not missing_required_label`), the view refers to it directly instead of
    # keeping the two in sync.
    missing_required_label = fields.Char(compute='_compute_missing_required_label')

    @api.depends('mode', 'partner_id.siret', 'partner_id.siren')
    def _compute_missing_required_label(self):
        for wizard in self:
            missing = wizard._sage_missing_required_fields()
            wizard.missing_required_label = ", ".join(missing) if missing else False

    def _sage_missing_required_fields(self):
        self.ensure_one()
        if self.mode != 'create':
            return []
        return [label for field_name, label in _SAGE_CREATE_REQUIRED_FIELDS if not self.partner_id[field_name]]

    def action_validate(self):
        self.ensure_one()
        field_name = 'sage_client_code' if self.role == 'client' else 'sage_vendor_code'
        if self.partner_id[field_name]:
            raise UserError(_(
                "%(partner)s already has a Sage code for this role -- probably resolved in the "
                "meantime. Close this wizard without validating it.",
                partner=self.partner_id.display_name,
            ))

        if self.mode == 'choose':
            if not self.selected_candidate_id:
                raise UserError(_("Select a third party from the list."))
            # A real Sage search result -- Sage has confirmed this code, hence the validated date
            # set in the same call (cf. `res.partner.write()`).
            date_field = self.partner_id._SAGE_CODE_VALIDATED_DATE_FIELD[field_name]
            self.partner_id.write({
                field_name: self.selected_candidate_id.code,
                date_field: fields.Date.context_today(self),
            })
        else:
            missing = self._sage_missing_required_fields()
            if missing:
                raise UserError(_(
                    "Cannot register this third party: %(missing)s missing on its Odoo record. "
                    "Complete the record before trying again.",
                    missing=", ".join(missing),
                ))
            if not self.new_code:
                raise UserError(_("Enter a code for this third party."))
            # Sage-side creation temporarily disabled (Q1 2027 transition: codes may need to be
            # usable before Sage itself has been set up to receive them -- cf. SPEC.md §0.2 point
            # 13). Only record the code locally for now, without calling the Sage API and
            # without a validated date (nothing has actually been confirmed by Sage yet). Revert
            # to the line below once the transition is over:
            # self.partner_id._sage_create_role(self.role, code=self.new_code)
            self.partner_id.write({field_name: self.new_code})

        return {'type': 'ir.actions.act_window_close'}


class SagePartnerResolveWizardCandidate(models.TransientModel):
    _name = 'sage.partner.resolve.wizard.candidate'
    _description = "Sage third-party candidate found by the search cascade"

    wizard_id = fields.Many2one('sage.partner.resolve.wizard', required=True, ondelete='cascade')
    code = fields.Char(readonly=True)
    name = fields.Char(readonly=True)

    def _compute_display_name(self):
        for candidate in self:
            candidate.display_name = "%s (%s)" % (candidate.code, candidate.name) if candidate.name else candidate.code
