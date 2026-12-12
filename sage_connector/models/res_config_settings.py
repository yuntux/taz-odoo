from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    sage_api_endpoint = fields.Char(related='company_id.sage_api_endpoint', readonly=False)
    sage_api_token = fields.Char(related='company_id.sage_api_token', readonly=False, groups='base.group_system')
    sage_etablissement_code = fields.Char(related='company_id.sage_etablissement_code', readonly=False)
