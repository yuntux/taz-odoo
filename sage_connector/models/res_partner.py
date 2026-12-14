import logging
import re
import traceback

from unidecode import unidecode

from odoo import _, api, fields, models
from odoo.addons.project_accounting.models.res_partner import PROTECTED_FIELD_LIST
from odoo.exceptions import AccessError, UserError, ValidationError

from .sage_client import (
    SAGE_ENTITY_PARTNER,
    SAGE_ENTITY_PARTNER_CLIENT,
    SAGE_ENTITY_PARTNER_VENDOR,
    SDataClient,
    SageConnectorError,
)

_logger = logging.getLogger(__name__)

# A "protected" record (already invoiced) must only be editable, Sage codes included, by a sales
# admin -- same rules as the third party's other accounting data (cf. project_accounting).
PROTECTED_FIELD_LIST.extend(['sage_client_code', 'sage_vendor_code'])

# SData join field to use for each exact criterion of the search cascade, in the order they are
# tried: SIRET, then SIREN (noSiren), then EU VAT number.
_SAGE_JOIN_FIELD_BY_CRITERION = {
    'siret': 'tiers.codeSIRET',
    'siren': 'tiers.noSiren',
    'vat': 'tiers.numeroTVACEE',
}


class ResPartner(models.Model):
    _inherit = 'res.partner'

    sage_client_code = fields.Char(
        string="Sage client third-party code", readonly=True, copy=False, tracking=True,
    )
    sage_client_code_validated_date = fields.Date(
        string="Sage client code confirmed on", readonly=True, copy=False, tracking=True,
        help="Set only when Sage has actually confirmed this code (a search match, or a role "
             "creation once that path is re-enabled) -- left empty while the code was only "
             "recorded locally without Sage's confirmation (e.g. during the Q1 2027 transition, "
             "cf. SPEC.md), or written through any other path. Automatically cleared if the code "
             "field is ever written without this date set in the same call -- see `write()`.",
    )
    sage_vendor_code = fields.Char(
        string="Sage vendor third-party code", readonly=True, copy=False, tracking=True,
    )
    sage_vendor_code_validated_date = fields.Date(
        string="Sage vendor code confirmed on", readonly=True, copy=False, tracking=True,
        help="See `sage_client_code_validated_date`.",
    )

    # Maps each code field to the field tracking whether Sage has actually confirmed it --
    # shared between the search cascade, the wizard, and `write()` below so the two stay in sync
    # wherever a code is set.
    _SAGE_CODE_VALIDATED_DATE_FIELD = {
        'sage_client_code': 'sage_client_code_validated_date',
        'sage_vendor_code': 'sage_vendor_code_validated_date',
    }

    def write(self, vals):
        # A code written without its confirmation date in the same call is, by construction,
        # not confirmed by Sage (or no longer is, if it's being changed) -- clear the date so it
        # can never describe a different code than the one actually on the record. This is what
        # lets `_sage_resolve_role`/`_sage_try_exact_criterion`/the wizard's "choose" branch set
        # both atomically to mark a confirmed match, while any other write (a manual edit on the
        # form, the wizard's "create" branch during the Q1 2027 transition, cf. SPEC.md) leaves
        # the code unconfirmed.
        for code_field, date_field in self._SAGE_CODE_VALIDATED_DATE_FIELD.items():
            if code_field in vals and date_field not in vals:
                vals = dict(vals, **{date_field: False})
        return super().write(vals)

    # ------------------------------------------------------------------
    # Payload (accounting third-party mapping)
    # ------------------------------------------------------------------

    def _sage_build_payload(self):
        self.ensure_one()
        caption = self.name
        if not self.is_company:
            caption = ("%s %s" % (self.first_name or '', self.name or '')).strip()
        payload = {
            'caption': caption,
            'sitesList': [{
                'code': 'PRINCIPAL',
                'caption': caption,
                'adresse': {
                    'nomRueVoie': self.street,
                    'complementAdresse': self.street2,
                    'indicationDistribution': self.street3,
                    'ville': self.city,
                    'codePostal': self.zip,
                    'pays': {'$url': "TPays(code eq '%s')" % self.country_id.code} if self.country_id else None,
                },
            }],
        }
        # Only sent if set on the Odoo side -- helps the search cascade find this third party
        # again next time, and avoids creating an incomplete third party when this data is
        # already known.
        if self.siret:
            payload['codeSIRET'] = self.siret
        if self.siren:
            payload['noSiren'] = self.siren
        if self.vat:
            payload['numeroTVACEE'] = self.vat
        return payload

    def _sage_normalize_root(self):
        self.ensure_one()
        return re.sub(r'[^A-Za-z0-9]', '', unidecode(self.name or '')).upper()

    def _sage_default_code(self, role):
        self.ensure_one()
        prefix = '411' if role == 'client' else '401'
        return prefix + self._sage_normalize_root()

    @staticmethod
    def _sage_eq_filter(field, value):
        """Builds a `<field> eq '<value>'` clause, escaping the single quote (doubled, OData
        convention) -- a name/SIRET/VAT number containing an apostrophe would otherwise break
        the filter syntax sent to Sage.
        """
        escaped = (value or '').replace("'", "''")
        return "%s eq '%s'" % (field, escaped)

    def _sage_exact_criteria(self):
        """Exact criteria of the cascade, in order -- used both by the silent automatic search
        and by the manual cascade, so a future criterion added to one is automatically picked up
        by the other.
        """
        self.ensure_one()
        return (('siret', self.siret), ('siren', self.siren), ('vat', self.vat))

    # ------------------------------------------------------------------
    # Search cascade
    # ------------------------------------------------------------------

    def _sage_try_exact_criterion(self, client, criterion, value):
        """Queries TClient and TFournisseur by joining on `criterion`, fills in each role code
        still missing if a *unique* result is found (an ambiguous match is never attached
        automatically, same path as the manual cascade `_sage_resolve_role`). Never touches a
        code already set.

        Returns `True` if a code was indeed found on Sage but could not be saved on the Odoo
        side (protected record, write blocked by `project_accounting` for a non-sales-admin user)
        -- so the caller can distinguish this case from "nothing found" (cf.
        `_sage_ensure_partner_code` in `account_move.py`).
        """
        self.ensure_one()
        join_field = _SAGE_JOIN_FIELD_BY_CRITERION[criterion]
        today = fields.Date.context_today(self)
        blocked = False
        if not self.sage_client_code:
            resources = client.get_all_pages(
                SAGE_ENTITY_PARTNER_CLIENT, params={'where': self._sage_eq_filter(join_field, value)},
            )
            if len(resources) == 1:
                try:
                    self.write({
                        'sage_client_code': resources[0].get('Caption'),
                        'sage_client_code_validated_date': today,
                    })
                except ValidationError:
                    blocked = True
        if not self.sage_vendor_code:
            resources = client.get_all_pages(
                SAGE_ENTITY_PARTNER_VENDOR, params={'where': self._sage_eq_filter(join_field, value)},
            )
            if len(resources) == 1:
                try:
                    self.write({
                        'sage_vendor_code': resources[0].get('Caption'),
                        'sage_vendor_code_validated_date': today,
                    })
                except ValidationError:
                    blocked = True
        return blocked

    def _sage_search_cascade_auto(self):
        """Silent automatic search, triggered when a piece is validated. Only tries the exact
        criteria (SIRET, SIREN, VAT) -- never the search by name, which requires human
        confirmation (cf. `_sage_resolve_role`, manual buttons).

        Returns `True` if a code was found on Sage for at least one role but could not be
        written (protected record) -- cf. `_sage_try_exact_criterion`.
        """
        self.ensure_one()
        if self.sage_client_code and self.sage_vendor_code:
            return False
        try:
            client = SDataClient(self.env)
        except Exception:
            _logger.warning("Sage connector: unable to build API client for partner search")
            _logger.warning(traceback.format_exc())
            return False
        blocked = False
        for criterion, value in self._sage_exact_criteria():
            if not value:
                continue
            try:
                if self._sage_try_exact_criterion(client, criterion, value):
                    blocked = True
            except Exception:
                _logger.warning("Sage connector: search failed for criterion %s", criterion)
                _logger.warning(traceback.format_exc())
            if self.sage_client_code and self.sage_vendor_code:
                return False
        return blocked

    def _sage_search_by_name(self, client, role_entity):
        """Search by name, last-resort criterion (company/individual grids) -- known and accepted
        limitation: sensitive to the case of the compared *value* (Odoo stores in uppercase, Sage
        in mixed case), neither `eq` nor `like` work around this on Sage's side.
        """
        self.ensure_one()
        if self.is_company:
            where = self._sage_eq_filter('tiers.raisonSociale', self.name)
        else:
            where = "%s and %s" % (
                self._sage_eq_filter('tiers.nom', self.name),
                self._sage_eq_filter('tiers.prenom', self.first_name),
            )
        return client.get_all_pages(role_entity, params={'where': where})

    def _sage_resolve_role(self, client, field_name, entity):
        """Cascade for a single role: SIRET, then SIREN, then VAT, then (if the role is still
        empty) company/person name -- stops at the **first** criterion that returns something,
        never falls further down. TODO: the "matricule" criterion (individuals) is not
        implemented: the matching Odoo and Sage fields have not been identified.

        Returns a dict:
        - {'status': 'already_resolved'}: field already set, Sage confirms the same code (or none
          of the exact criteria found anything different);
        - {'status': 'filled', 'code': ...}: field empty, a single result found, code written;
        - {'status': 'differs', 'code': ...}: field already set, Sage returns a different code
          (never overwritten automatically);
        - {'status': 'ambiguous', 'candidates': [...]}: several results on the same criterion,
          human confirmation required;
        - {'status': 'not_found'}: nothing found on any criterion, propose creation.
        """
        self.ensure_one()
        date_field = self._SAGE_CODE_VALIDATED_DATE_FIELD[field_name]
        already_resolved = bool(self[field_name])
        for criterion, value in self._sage_exact_criteria():
            if not value:
                continue
            join_field = _SAGE_JOIN_FIELD_BY_CRITERION[criterion]
            resources = client.get_all_pages(entity, params={'where': self._sage_eq_filter(join_field, value)})
            if not resources:
                continue
            if already_resolved:
                found_code = resources[0].get('Caption')
                if found_code == self[field_name]:
                    return {'status': 'already_resolved'}
                return {'status': 'differs', 'code': found_code}
            if len(resources) == 1:
                code = resources[0].get('Caption')
                self.write({field_name: code, date_field: fields.Date.context_today(self)})
                return {'status': 'filled', 'code': code}
            return {'status': 'ambiguous', 'candidates': resources}

        if already_resolved:
            return {'status': 'already_resolved'}

        found = self._sage_search_by_name(client, entity)
        if not found:
            return {'status': 'not_found'}
        if len(found) == 1:
            code = found[0].get('Caption')
            self.write({field_name: code, date_field: fields.Date.context_today(self)})
            return {'status': 'filled', 'code': code}
        return {'status': 'ambiguous', 'candidates': found}

    # ------------------------------------------------------------------
    # Creating a role
    # ------------------------------------------------------------------

    def _sage_create_role(self, role, code=None):
        """Creates the third party (POST gentiers/TTiers) then the requested role (EXEC
        creerClient/creerFournisseur) in the same $batch, and rereads the actual Caption of the
        created role (Sage may re-prefix the submitted code) before saving it.
        """
        self.ensure_one()
        client = SDataClient(self.env)
        code = code or self._sage_default_code(role)
        payload = dict(self._sage_build_payload(), code=code)
        exec_method = 'creerClient' if role == 'client' else 'creerFournisseur'
        operations = [
            {'$httpMethod': 'POST', '$url': SAGE_ENTITY_PARTNER, '$uuid': 'newTiers', '$shareLevel': 1, **payload},
            {'$httpMethod': 'EXEC', '$url': '%s(newTiers)/%s' % (SAGE_ENTITY_PARTNER, exec_method)},
        ]
        try:
            client.batch(operations)
        except SageConnectorError as exc:
            if "existe déjà" in str(exc):
                # A third party with this code genuinely exists in the Sage database, but the
                # search cascade didn't find it on any criterion: it most likely exists but is
                # not shared/accessible for the calling company (observed in the sandbox). This
                # isn't something the connector can resolve on its own (sharing is managed on
                # Sage's side), a human must step in.
                raise UserError(_(
                    "Could not create third party %(code)s: a third party with this code already "
                    "exists in Sage, but is not shared with your company. Contact the accounting "
                    "department so they can share this third party with your company on Sage, "
                    "then try again.",
                    code=code,
                )) from exc
            # Generic message if the diagnosis doesn't match any known case (or if Sage's exact
            # wording changes one day) -- a human in front of the wizard must always see a clean
            # message, never the raw technical trace. The detail stays in the server logs for
            # debugging (cf. `_logger.warning` below).
            _logger.warning("Sage connector: failed to create third party %s (%s)", code, exc)
            raise UserError(_(
                "Creating third party %(code)s on Sage failed. See the server logs for details, "
                "or contact the accounting department if the problem persists.",
                code=code,
            )) from exc
        role_entity = SAGE_ENTITY_PARTNER_CLIENT if role == 'client' else SAGE_ENTITY_PARTNER_VENDOR
        actual_caption = self._sage_reread_role_caption(client, role_entity, code)
        field_name = 'sage_client_code' if role == 'client' else 'sage_vendor_code'
        date_field = self._SAGE_CODE_VALIDATED_DATE_FIELD[field_name]
        self.write({field_name: actual_caption or code, date_field: fields.Date.context_today(self)})
        return actual_caption or code

    @api.model
    def _sage_reread_role_caption(self, client, role_entity, code):
        resources = client.get_all_pages(role_entity, params={'where': self._sage_eq_filter('tiers.code', code)})
        return resources[0].get('Caption') if resources else None

    # ------------------------------------------------------------------
    # Manual trigger
    # ------------------------------------------------------------------

    @api.model
    def _sage_notification(self, message, notification_type):
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': _("Sage"), 'message': message, 'type': notification_type},
        }

    _SAGE_ROLE_LABEL = {'client': "client", 'vendor': "vendor"}
    _SAGE_ROLE_INFO = {
        'client': ('sage_client_code', SAGE_ENTITY_PARTNER_CLIENT),
        'vendor': ('sage_vendor_code', SAGE_ENTITY_PARTNER_VENDOR),
    }

    def action_sage_resolve_client(self):
        return self._sage_resolve_button('client')

    def action_sage_resolve_vendor(self):
        return self._sage_resolve_button('vendor')

    def _sage_resolve_button(self, role):
        """Manual button, one per role: runs `_sage_resolve_role` and turns its result into a
        toast, or opens the minimal wizard (choice among several candidates, or creation if
        nothing found).
        """
        self.ensure_one()
        # The `groups=` set on the button in the view only hides it in the UI -- it doesn't
        # block a direct call to the action. Same check as the one the wizard requires (ACL
        # `account.group_account_user`), also verified here for real server-side protection.
        if not self.env.user.has_group('account.group_account_user'):
            raise AccessError(_(
                "Only an accounting user can search for or create a Sage third-party code.",
            ))
        field_name, entity = self._SAGE_ROLE_INFO[role]
        role_label = self._SAGE_ROLE_LABEL[role]
        client = SDataClient(self.env)
        result = self._sage_resolve_role(client, field_name, entity)
        status = result['status']

        if status == 'already_resolved':
            return self._sage_notification(
                _("This third party already has a %(role)s code on Sage.", role=role_label), 'success',
            )
        if status == 'filled':
            return self._sage_notification(_(
                "%(role)s code found and saved on Sage: %(code)s",
                role=role_label, code=result['code'],
            ), 'success')
        if status == 'differs':
            return self._sage_notification(_(
                "Sage returns a different %(role)s code (%(code)s) -- check manually before "
                "changing anything.",
                role=role_label, code=result['code'],
            ), 'warning')

        if status == 'ambiguous':
            candidate_vals = [(0, 0, {
                'code': candidate.get('Caption'),
                'name': candidate.get('raisonSociale') or candidate.get('Caption'),
            }) for candidate in result['candidates']]
            wizard = self.env['sage.partner.resolve.wizard'].create({
                'partner_id': self.id, 'role': role, 'mode': 'choose',
                'candidate_ids': candidate_vals,
            })
        else:  # not_found
            wizard = self.env['sage.partner.resolve.wizard'].create({
                'partner_id': self.id, 'role': role, 'mode': 'create',
                'new_code': self._sage_default_code(role),
            })
        return {
            'type': 'ir.actions.act_window',
            'name': _("Resolving the %(role)s third party on Sage", role=role_label),
            'res_model': 'sage.partner.resolve.wizard',
            'view_mode': 'form',
            'res_id': wizard.id,
            'target': 'new',
        }
