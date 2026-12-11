import logging
import re
import traceback
import uuid as uuid_module
from datetime import datetime, time
from zoneinfo import ZoneInfo

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .sage_client import (
    SAGE_ENTITY_JOURNAL_IMPORT_ENTRY,
    SAGE_ENTITY_JOURNAL_IMPORT_EXECUTE,
    SAGE_ENTITY_JOURNAL_IMPORT_SESSION,
    SDataClient,
)

_logger = logging.getLogger(__name__)

SAGE_JOURNAL_ENTRY_TYPE = "Brouillard"

# "VA" (avoir client) reste une hypothèse non confirmée (par symétrie avec FC). Côté fournisseur,
# "FF" = Factures fournisseurs, "AF" = Avoir fournisseurs (liste IHM Sage, SPEC.md §6.3.2) -- plusieurs
# autres types fournisseur existent (FFM, FFS, FFTVA...) mais leur critère de choix n'est pas encore
# identifié, cf. TODO dans SPEC.md §6.3.2.
SAGE_DOCUMENT_TYPE_BY_MOVE_TYPE = {
    'out_invoice': 'FC',
    'out_refund': 'VA',
    'in_invoice': 'FF',
    'in_refund': 'AF',
    # Écriture diverse ("entry") -- la portée (`_sage_is_in_scope`) couvre bien ce type, mais ce
    # mapping ne l'avait pas, ce qui envoyait un `typePiece: null` à Sage (SPEC.md §6.3.2 : "OD").
    'entry': 'OD',
}

# Pièces intragroupe (le tiers est lui-même une société du groupe, identifié par
# `res.company.partner_id`) : type de pièce distinct. TODO : équivalent non confirmé pour un avoir
# client intragroupe, ni pour un avoir fournisseur intragroupe (FFI, ou AF comme pour un avoir
# fournisseur normal ? -- à trancher avec Mercuria/MC2I, cf. SPEC.md §6.3.2).
SAGE_INTRAGROUP_DOCUMENT_TYPE_BY_MOVE_TYPE = {
    'out_invoice': 'FCI',
    'in_invoice': 'FFI',
}

SAGE_PARTNER_CODE_FIELD_BY_MOVE_TYPE = {
    'out_invoice': 'sage_client_code',
    'out_refund': 'sage_client_code',
    'in_invoice': 'sage_vendor_code',
    'in_refund': 'sage_vendor_code',
}

_SAGE_SUCCESS_MESSAGE_RE = re.compile(r"Enregistrement pièce n°")

# Préfixes de compte général (classe PCG) nécessitant une ligne analytique "A" en plus de la ligne
# générale "G" (confirmé en bac à sable le 2026-12-10/11, cf. SPEC.md §6.3.2) -- valeur technique
# exigée par Sage, sans rapport avec l'analytique Odoo. Extensible à la classe 2 (immobilisations)
# le jour venu, en ajoutant simplement '2' ici.
SAGE_ANALYTIC_ACCOUNT_CLASS_PREFIXES = ('6', '7')

# Limite confirmée empiriquement sur le bac à sable (bissection le 2026-11-08) : un `libelleEcriture`
# de plus de 128 caractères fait échouer l'EXEC avec un message générique "(TranBatch) Erreur de
# transaction :1", sans rapport avec le vrai contenu -- aucune limite documentée officiellement.
SAGE_LIBELLE_MAX_LENGTH = 128

SAGE_TIMEZONE = ZoneInfo('Europe/Paris')


class AccountMove(models.Model):
    _inherit = 'account.move'

    sage_sync_status = fields.Selection([
        ('to_send', 'À envoyer'),
        ('sent', 'Envoyé'),
        ('to_update', 'À mettre à jour'),
    ], copy=False, readonly=True, tracking=True)

    # ------------------------------------------------------------------
    # Portée (SPEC.md §6.2.1 point 0)
    # ------------------------------------------------------------------

    def _sage_is_in_scope(self):
        """La portée ne dépend que du journal et de la date (§6.2.1 point 0) -- elle couvre tout
        type de pièce (y compris une écriture diverse `entry`), pas seulement les factures/avoirs.
        Le `move_type` n'intervient que pour savoir QUEL code tiers est requis (cf.
        `_sage_ensure_partner_code`), pas pour décider si la pièce est concernée ou non.
        """
        self.ensure_one()
        journal = self.journal_id
        if not journal.sage_sync_date_start:
            return False
        move_date = self.date
        if not move_date or move_date <= journal.sage_sync_date_start:
            return False
        if journal.sage_sync_date_end and move_date >= journal.sage_sync_date_end:
            return False
        return True

    # ------------------------------------------------------------------
    # Validation (§6.2.1)
    # ------------------------------------------------------------------

    def _sage_ensure_partner_code(self):
        """Contrôle bloquant (§6.2.1 point 1) : tente d'abord la recherche automatique silencieuse
        (§7.4.2 critères exacts uniquement) avant de bloquer la validation.
        """
        self.ensure_one()
        field_name = SAGE_PARTNER_CODE_FIELD_BY_MOVE_TYPE.get(self.move_type)
        if not field_name:
            return
        partner = self.partner_id
        if partner[field_name]:
            return
        blocked = partner._sage_search_cascade_auto()
        if partner[field_name]:
            return
        if blocked:
            # Sage a bien renvoyé un code, mais l'écriture sur la fiche a été refusée (fiche
            # protégée -- déjà facturée -- et utilisateur courant non-ADV, cf.
            # `project_accounting`). Un message "aucun code trouvé" serait trompeur ici.
            raise UserError(_(
                "Un code Sage a été trouvé pour %(partner)s mais n'a pas pu être enregistré car sa "
                "fiche est protégée (déjà facturée) : seul un utilisateur du service comptabilité "
                "peut l'enregistrer. Demandez-lui d'ouvrir la fiche et d'utiliser le bouton "
                "« Rechercher / créer sur Sage ».",
                partner=partner.display_name,
            ))
        raise UserError(_(
            "Aucun code Sage trouvé pour le tiers %(partner)s. Ouvrez sa fiche contact et "
            "utilisez le bouton « Rechercher / créer sur Sage » avant de valider cette pièce.",
            partner=partner.display_name,
        ))

    def action_post(self):
        in_scope = self.filtered(lambda m: m._sage_is_in_scope())
        for move in in_scope:
            move._sage_ensure_partner_code()

        res = super().action_post()

        for move in in_scope:
            if not move.sage_sync_status:
                move.sage_sync_status = 'to_send'
            elif move.sage_sync_status == 'sent':
                move.sage_sync_status = 'to_update'
        if in_scope:
            self.env['account.move']._sage_process_pending_batch()
        return res

    # ------------------------------------------------------------------
    # Suppression (§6.2.2)
    # ------------------------------------------------------------------

    def _sage_is_locked(self):
        """Pièce déjà envoyée (ou en attente de mise à jour) sur Sage -- ne doit plus pouvoir être
        supprimée, ni directement ni via une de ses lignes (cf. `account.move.line.unlink`, qui
        réutilise ce même prédicat pour ne pas dupliquer la règle de blocage en deux versions
        indépendantes).
        """
        self.ensure_one()
        return self.sage_sync_status in ('sent', 'to_update')

    def unlink(self):
        blocked = self.filtered(lambda m: m._sage_is_locked())
        if blocked:
            raise UserError(_(
                "Ces pièces ont déjà été envoyées à Sage et ne peuvent plus être supprimées : "
                "%(names)s. Il faut les contre-passer plutôt que les supprimer.",
                names=", ".join(blocked.mapped('name')),
            ))
        return super().unlink()

    # ------------------------------------------------------------------
    # Mapping écriture (§6.3)
    # ------------------------------------------------------------------

    @api.model
    def _sage_intragroup_partner_ids(self):
        """Partenaires de toutes les sociétés du groupe -- précalculé une fois pour tout un lot
        (cf. `_sage_process_pending_batch`) au lieu d'une requête SQL par pièce dans
        `_sage_is_intragroup_partner`.
        """
        return set(self.env['res.company'].sudo().search([]).mapped('partner_id').ids)

    def _sage_is_intragroup_partner(self, intragroup_partner_ids=None):
        """Le tiers facturé est-il lui-même une société du groupe (identifiée par
        `res.company.partner_id`) ? Détermine le type de pièce FC/FCI (§6.3).
        """
        self.ensure_one()
        if intragroup_partner_ids is None:
            intragroup_partner_ids = self._sage_intragroup_partner_ids()
        commercial_partner_id = self.partner_id.commercial_partner_id.id
        return (
            commercial_partner_id in intragroup_partner_ids
            and commercial_partner_id != self.company_id.partner_id.id
        )

    def _sage_document_type(self, intragroup_partner_ids=None):
        self.ensure_one()
        is_intragroup = (
            self.move_type in SAGE_INTRAGROUP_DOCUMENT_TYPE_BY_MOVE_TYPE
            and self._sage_is_intragroup_partner(intragroup_partner_ids)
        )
        if is_intragroup:
            return SAGE_INTRAGROUP_DOCUMENT_TYPE_BY_MOVE_TYPE[self.move_type]
        return SAGE_DOCUMENT_TYPE_BY_MOVE_TYPE.get(self.move_type)

    @staticmethod
    def _sage_datetime(value):
        """Sage attend un datetime ISO-8601 complet, pas une simple date -- format confirmé
        empiriquement (SPEC.md §6.3.4) sur un exemple fonctionnel. Minuit heure de Paris, avec
        décalage explicite (`+01:00`/`+02:00` selon la période de l'année) plutôt qu'un suffixe
        `Z` UTC -- demandé explicitement le 2026-12-11, cohérent avec l'exemple fourni par
        l'utilisateur (`MC2I_INVOIC_...json`).
        """
        if not value:
            return ''
        return datetime.combine(value, time.min, tzinfo=SAGE_TIMEZONE).isoformat()

    def _sage_build_journal_entry_lines(self, session_uuid, intragroup_partner_ids=None):
        """Construit les opérations `$batch` (une par account.move.line au solde non nul) pour
        cette pièce, prêtes à être insérées dans son propre `$batch` (§6.2.1 point 3 -- un `$batch`
        distinct par pièce, plus de session partagée entre plusieurs pièces).
        """
        self.ensure_one()
        company = self.company_id
        common = {
            'codeJournal': self.journal_id.sage_journal_code,
            # L'identifiant Odoo (stable, jamais réutilisé) plutôt que `self.name` (une séquence,
            # théoriquement sujette à réinitialisation) -- demandé explicitement le 2026-12-11,
            # `numeroPiece` devant être unique dans la base Sage (SPEC.md §9.1).
            'numeroPiece': str(self.id),
            'datePiece': self._sage_datetime(self.date),
            'dateEcheance': self._sage_datetime(self.invoice_date_due or self.date),
            'deviseEcriture': self.currency_id.name,
            'deviseTenueCompte': company.currency_id.name,
            'etablissement': company.sage_etablissement_code,
            'typeEcriture': SAGE_JOURNAL_ENTRY_TYPE,
            'typePiece': self._sage_document_type(intragroup_partner_ids),
            'urlScanPiece': "%s/mail/view?model=account.move&res_id=%s" % (self.get_base_url(), self.id),
            # `LibellePiece`/`sInvoiceNumber` : le numéro de pièce lisible (`self.name`), là où
            # `numeroPiece` porte désormais l'identifiant technique Odoo -- ajoutés le 2026-12-11,
            # cf. exemple `MC2I_INVOIC_...json`.
            'LibellePiece': self.name,
            'sInvoiceNumber': self.name,
        }
        partner_code_field = SAGE_PARTNER_CODE_FIELD_BY_MOVE_TYPE.get(self.move_type)

        operations = []
        index = 0
        for line in self.line_ids.filtered('balance'):
            entry = dict(common)
            entry.update({
                'compteGeneral': line.account_id.code,
                'sens': 'D' if line.balance > 0 else 'C',
                'montant': abs(line.balance),
                'montantEnDevise': abs(line.balance),
                'libelleEcriture': (line.name or self.ref or self.name or '')[:SAGE_LIBELLE_MAX_LENGTH],
                # Identifiant Odoo de la ligne -- ajouté le 2026-12-11, cf. exemple
                # `MC2I_INVOIC_...json`.
                'referenceExterne': str(line.id),
            })
            is_collectif_line = line.account_id.account_type in ('asset_receivable', 'liability_payable')
            entry['typeCompte'] = 'X' if is_collectif_line else 'G'
            if is_collectif_line:
                code = line.partner_id[partner_code_field] if line.partner_id and partner_code_field else False
                if code:
                    entry['compteAuxiliaire'] = code
                # `preferred_payment_method_line_id` lit déjà le bon sens (entrant pour une
                # facture client, sortant pour une facture fournisseur, cf. `account.move`
                # standard) -- ajouté le 2026-12-11. Optionnel : omis si la méthode de paiement
                # n'a pas de correspondance Sage configurée (`sage_mode_paiement`).
                mode_paiement = self.preferred_payment_method_line_id.sage_mode_paiement
                if mode_paiement:
                    entry['modePaiement'] = mode_paiement

            # `profilTVA` -- ajouté le 2026-12-11. Sage en déduit le compte de TVA (classe 4)
            # associé à cette écriture (cf. SPEC.md §6.3.2). Optionnel, omis si rien n'est
            # configuré ou si la ligne est ambiguë.
            if line.tax_repartition_line_id:
                # Ligne de TVA générée par le moteur de taxe -- le profil dépend de la
                # répartition précise (déductible/collecté peuvent différer pour une même taxe,
                # cf. TVA intracommunautaire autoliquidée).
                profil_tva = line.tax_repartition_line_id.sage_profil_tva
                if profil_tva:
                    entry['profilTVA'] = profil_tva
            elif len(line.tax_ids) == 1:
                # Ligne HT portant une seule taxe -- cas non ambigu.
                profil_tva = line.tax_ids.sage_profil_tva_ht
                if profil_tva:
                    entry['profilTVA'] = profil_tva
            elif len(line.tax_ids) > 1:
                # Plusieurs taxes sur la même ligne : impossible de choisir un profil sans
                # ambiguïté -- omis, mais loggué explicitement plutôt que silencieusement
                # (demandé explicitement le 2026-12-11).
                _logger.warning(
                    "Sage connector: piece %s, line %s has %d taxes, profilTVA omitted "
                    "(ambiguous)", self.name, line.id, len(line.tax_ids),
                )
            entry.update({
                '$httpMethod': 'POST',
                '$url': SAGE_ENTITY_JOURNAL_IMPORT_ENTRY,
                '$uuid': 'line-%s' % index,
                'SessionImport': {'$uuid': session_uuid},
            })
            operations.append(entry)
            index += 1

            account_class = (line.account_id.code or '')[:1]
            if account_class in SAGE_ANALYTIC_ACCOUNT_CLASS_PREFIXES:
                axe = self.journal_id.sage_axe_analytique
                section = self.journal_id.sage_section_analytique
                if not axe or not section:
                    raise UserError(_(
                        "Le journal %(journal)s n'a pas d'axe/section analytique Sage par défaut "
                        "configuré (requis pour les lignes sur un compte de classe %(classes)s).",
                        journal=self.journal_id.display_name,
                        classes="/".join(SAGE_ANALYTIC_ACCOUNT_CLASS_PREFIXES),
                    ))
                # Jamais un compte collectif (classe 6/7 != receivable/payable) : `entry` ne porte
                # donc jamais de `compteAuxiliaire` à ce stade, pas besoin de l'exclure ici.
                analytic_entry = dict(entry)
                analytic_entry.update({
                    'typeCompte': 'A',
                    'axeAnalytique': axe,
                    'sectionAnalytique': section,
                    '$uuid': 'line-%s' % index,
                })
                operations.append(analytic_entry)
                index += 1
        return operations

    # ------------------------------------------------------------------
    # Envoi (§6.2.1 point 3)
    # ------------------------------------------------------------------

    @api.model
    def _sage_process_pending_batch(self):
        # Filtré sur la société courante : un seul `SDataClient` (lié à `env.company`) est
        # construit pour tout le lot, il ne doit pas mélanger les pièces d'autres sociétés qui
        # auraient chacune leur propre contrat/endpoint Sage.
        # `to_update` est volontairement exclu : aucune méthode API de mise à jour d'une écriture
        # déjà importée n'existe (SPEC.md §6.2.1 point 4 / §4), et la structure même de la base Sage
        # (TPIECE/TECRITURE ne référencent que le lot/la session d'import, jamais la ligne de
        # staging d'origine) exclut qu'un `PUT` sur cette ligne de staging ait le moindre effet
        # après coup. La correction d'une pièce déjà envoyée passe par une contre-passation
        # (nouvelle pièce), pas par ce mécanisme -- reste visible en `to_update` pour signaler
        # qu'un humain doit faire cette contre-passation.
        moves = self.search([
            ('sage_sync_status', '=', 'to_send'), ('company_id', '=', self.env.company.id),
        ])
        if not moves:
            return
        try:
            client = SDataClient(self.env)
        except Exception:
            _logger.warning("Sage connector: unable to build API client, skipping this pass")
            _logger.warning(traceback.format_exc())
            return

        intragroup_partner_ids = self._sage_intragroup_partner_ids()

        # Un `$batch` distinct par pièce (corrigé le 2026-12-11, SPEC.md §6.2.1 point 3) -- plus de
        # session partagée entre plusieurs pièces : une pièce malformée ou rejetée n'affecte plus
        # les autres, et la réponse d'un `$batch` ne concerne jamais qu'une seule pièce (plus besoin
        # de corréler plusieurs pièces dans les mêmes `$messages`, cf. §6.3.4).
        for move in moves:
            move._sage_send_one(client, intragroup_partner_ids)

    def _sage_send_one(self, client, intragroup_partner_ids):
        self.ensure_one()
        session_uuid = 'session'
        now = datetime.now()
        # Préfixé par le numéro de pièce (demandé explicitement) : facilite le rapprochement d'une
        # session Sage avec sa pièce Odoo sans avoir à rouvrir le détail de l'écriture.
        session_caption = "%s-%s%03d-%s" % (
            self.name, now.strftime('%Y%m%d%H%M%S'), now.microsecond // 1000, uuid_module.uuid4().hex,
        )
        # `CompteEquilibre` n'est jamais renseigné (cf. SPEC.md §5.2/§6.3.1 -- confirmé non
        # obligatoire par test en direct le 2026-12-10/11, §9.2) : les lignes envoyées sont
        # toujours équilibrées par construction, un compte d'équilibre masquerait un bug de
        # mapping au lieu de le faire échouer.
        session_operation = {
            '$httpMethod': 'POST',
            '$url': SAGE_ENTITY_JOURNAL_IMPORT_SESSION,
            '$uuid': session_uuid,
            'Caption': session_caption,
        }

        try:
            line_operations = self._sage_build_journal_entry_lines(session_uuid, intragroup_partner_ids)
        except Exception:
            _logger.warning("Sage connector: unable to build lines for piece %s", self.name)
            _logger.warning(traceback.format_exc())
            return
        if not line_operations:
            return

        operations = [session_operation] + line_operations
        operations.append({
            '$': {'$transaction': ['commit']},
            '$httpMethod': 'EXEC',
            '$url': SAGE_ENTITY_JOURNAL_IMPORT_EXECUTE,
            '$uuid': 'processus',
            '$resource': {
                'codeSessionInf': session_caption,
                'codeSessionSup': session_caption,
                'importerExterne': True,
            },
        })

        try:
            result = client.batch(operations)
        except Exception:
            _logger.warning("Sage connector: batch send failed for piece %s, remains to_send", self.name)
            _logger.warning(traceback.format_exc())
            return

        # L'opération EXEC ci-dessus porte son propre `$transaction: ['commit']` -- Sage l'a donc
        # déjà appliqué de façon définitive à cet instant, indépendamment de la transaction Odoo en
        # cours. Committer immédiatement l'écriture `sage_sync_status` qui suit (dans
        # `_sage_apply_batch_result`) pour qu'un rollback Odoo ultérieur (plus haut dans l'appelant,
        # ex. `action_post`) ne puisse jamais faire "oublier" un envoi déjà irréversible côté Sage
        # et le renvoyer en double au prochain passage.
        self._sage_apply_batch_result(result)
        if self._can_commit():
            self.env.cr.commit()

    def _sage_apply_batch_result(self, result):
        """Lecture du résultat (§6.2.1 point 3, §6.3.4) : un `$httpStatus` 200 sur l'exécution ne
        garantit pas que la pièce a été acceptée -- il faut un signal explicite avant de la marquer
        `sent`.

        Un seul `$batch` par pièce désormais (§6.2.1 point 3) : la réponse ne concerne jamais qu'une
        seule pièce, donc plus besoin de corréler plusieurs pièces dans les mêmes `$messages`. Le
        message "Enregistrement pièce n° X" ne cite **pas** le `numeroPiece` envoyé -- sur ce
        dossier Sage, X est un numéro généré par Sage (établissement+période+journal+séquence), sans
        rapport avec `self.name` (constaté en bac à sable le 2026-12-10/11, SPEC.md §6.3.4) -- mais
        comme il n'y a qu'une seule pièce par appel, sa seule présence suffit à conclure au succès,
        sans avoir besoin de corréler nommément.
        """
        self.ensure_one()
        resources = result.get('$resources', []) if isinstance(result, dict) else []
        exec_resource = next((r for r in resources if r.get('$httpMethod') == 'EXEC'), None)
        messages = (exec_resource or {}).get('$messages') or []

        if any(_SAGE_SUCCESS_MESSAGE_RE.search(message) for message in messages):
            self.sage_sync_status = 'sent'
        else:
            # Rejetée (ex. doublon de `numeroPiece`, déséquilibre -- confirmé par test en direct,
            # SPEC.md §9.1/§9.2) ou absente de la réponse pour une autre raison : reste `to_send`
            # dans tous les cas, retentée au prochain passage (validation suivante ou cron de
            # rattrapage).
            _logger.warning(
                "Sage connector: piece %s rejected or undetermined: %s", self.name, "; ".join(messages),
            )
