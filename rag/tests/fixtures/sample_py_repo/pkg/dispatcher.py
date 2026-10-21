"""Route incident alerts to responders."""

from pkg.channels import SmsChannel


class AlertDispatcher:
    """Chooses a responder by severity and sends the alert."""

    def __init__(self, channel: SmsChannel, responders):
        self.channel = channel
        self.responders = responders

    def pick_responder(self, severity: int):
        """The first responder whose minimum severity is met."""
        for responder in self.responders:
            if severity >= responder["min_severity"]:
                return responder
        return None

    def dispatch(self, alert: dict):
        """Send one alert; returns the responder it went to."""
        responder = self.pick_responder(alert["severity"])
        if responder is None:
            raise LookupError("no responder for severity %s" % alert["severity"])
        self.channel.send(responder["phone"], alert["text"])
        return responder
