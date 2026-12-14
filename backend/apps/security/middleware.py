import logging

from . import detection

log = logging.getLogger('geocrop.security')


class SecurityWatchMiddleware:
    """Feeds scanner heuristics. Observes only; a failure here is logged and
    swallowed so detection can never take the site down."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        try:
            detection.on_response(request, response)
        except Exception:
            log.exception('security watch failed')
        return response
