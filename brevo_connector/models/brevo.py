import time

import requests

from odoo import _
from odoo.exceptions import ValidationError

import logging
_logger = logging.getLogger(__name__)

##################################################################
##########                SET PARAMETERS                ##########
##################################################################

BREVO_API_URL = "https://api.brevo.com/v3"
BREVO_API_TIMEOUT = 60
BREVO_API_PAGE_SIZE = 2500  # valeur par défaut de l'API Brevo pour /smtp/statistics/events
# Limite de débit Brevo sur /smtp/statistics/events : 5 requêtes par minute et 2 par seconde (plan de base).
# Le rattrapage fait au moins une requête par type d'événement (6) : il dépasse donc la limite à chaque passage.
# Sur une réponse HTTP 429, on attend la réouverture de la fenêtre (en-tête x-sib-ratelimit-reset, en secondes) puis on réessaie.
BREVO_API_MAX_RETRIES = 4
BREVO_API_DEFAULT_WAIT = 60  # attente si Brevo n'indique pas le délai (valeur recommandée par Brevo)
BREVO_API_MAX_WAIT = 120  # plafond d'une attente, au cas où Brevo renverrait un délai aberrant


##################################################################
##########                 REST CLIENT                  ##########
##################################################################
class ClientRestBrevo:
    """Client minimaliste de l'API Brevo v3 (lecture seule).

    Documentation : https://developers.brevo.com/reference/get-email-event-report
    Authentification par clé API (en-tête `api-key`), stockée dans le paramètre système `brevo_api_key`.
    """

    def __init__(self, env):
        self.env = env
        self.API_KEY = self.env['ir.config_parameter'].sudo().get_param("brevo_api_key")
        if not self.API_KEY:
            raise ValidationError(_("Client API Brevo inactif car le paramètre système Odoo brevo_api_key n'est pas valorisé."))

    def get_transactional_events(self, event, start_date, end_date):
        """Renvoie (générateur) les événements transactionnels Brevo d'un type donné sur une période.

        :param event: type d'événement de l'API Brevo (hardBounces, softBounces, invalid, blocked, spam, unsubscribed)
        :param start_date, end_date: dates (date) incluses ; l'API refuse une période de plus de 90 jours
        """
        offset = 0
        while True:
            params = {
                'event': event,
                'startDate': start_date.isoformat(),
                'endDate': end_date.isoformat(),
                'limit': BREVO_API_PAGE_SIZE,
                'offset': offset,
                'sort': 'asc',
            }
            _logger.debug("API Brevo : lecture des événements %s du %s au %s (offset %s)", event, start_date, end_date, offset)
            response = self._get("/smtp/statistics/events", params)
            events = response.json().get('events') or []
            yield from events
            if len(events) < BREVO_API_PAGE_SIZE:
                break
            offset += BREVO_API_PAGE_SIZE

    def _get(self, path, params):
        """Appel GET de l'API Brevo ; en cas de dépassement de la limite de débit (HTTP 429), attend que Brevo rouvre
        la fenêtre puis réessaie (au plus BREVO_API_MAX_RETRIES fois)."""
        attempt = 0
        while True:
            try:
                response = requests.get(
                    BREVO_API_URL + path,
                    headers={'api-key': self.API_KEY, 'accept': 'application/json'},
                    params=params,
                    timeout=BREVO_API_TIMEOUT,
                )
            except requests.RequestException as e:
                raise ValidationError(_("Impossible de joindre l'API Brevo : %s", e))
            if response.status_code == 429 and attempt < BREVO_API_MAX_RETRIES:
                attempt += 1
                wait = self._rate_limit_wait(response)
                _logger.info("API Brevo : limite de débit atteinte sur %s, nouvelle tentative %s/%s dans %s s", path, attempt, BREVO_API_MAX_RETRIES, wait)
                time.sleep(wait)
                continue
            if response.status_code == 429:
                raise ValidationError(_(
                    "Limite de débit de l'API Brevo atteinte (HTTP 429) malgré %(retries)s nouvelles tentatives. "
                    "Une autre application utilise peut-être la même clé API : réessayez dans quelques minutes.",
                    retries=BREVO_API_MAX_RETRIES))
            if response.status_code != 200:
                raise ValidationError(_("Erreur de l'API Brevo (HTTP %(status)s) : %(content)s", status=response.status_code, content=response.text[:500]))
            return response

    @staticmethod
    def _rate_limit_wait(response):
        """Délai d'attente (secondes) avant de réessayer après un HTTP 429 : en-tête x-sib-ratelimit-reset + 1 s de marge."""
        try:
            reset = float(response.headers.get('x-sib-ratelimit-reset'))
        except (TypeError, ValueError):
            return BREVO_API_DEFAULT_WAIT
        return min(max(reset, 0) + 1, BREVO_API_MAX_WAIT)
