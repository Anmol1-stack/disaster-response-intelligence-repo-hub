# Sample Python repository

A tiny Python project used by the tests: an alert dispatcher that routes
incident reports to responders.

## Dispatching alerts

`AlertDispatcher.dispatch` picks the responder by severity and sends the
message through the configured channel.
