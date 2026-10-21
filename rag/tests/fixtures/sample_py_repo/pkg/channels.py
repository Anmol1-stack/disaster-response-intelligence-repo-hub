"""Delivery channels."""

import json
import urllib.request


class SmsChannel:
    """Posts alert texts to an SMS gateway."""

    def __init__(self, gateway_url: str):
        self.gateway_url = gateway_url

    def send(self, phone: str, text: str):
        """POST the message to the SMS gateway as JSON."""
        body = json.dumps({"to": phone, "text": text}).encode("utf-8")
        request = urllib.request.Request(self.gateway_url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status
