# Say why nothing happened

- A message that is only stored or only logged is not shown. If an action cannot go ahead, keep what the person typed and say why next to the control they used.
- Anything that opens over the map needs its own close button, with focus moved to a visible control afterwards.
- Promise a next step (such as contact details) only from fields the result really has.
- Start a request timeout after any browser permission question. The geolocation `timeout` option starts only once permission is given, so an unanswered question needs its own limit.
