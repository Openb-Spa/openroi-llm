"""The router (spec 006, ADR-032): which deployment a call's next attempt goes to.

Pure logic over what it is given: the configuration's groups, a random source
and a clock. It has neither of its own, sends nothing and logs nothing. The call
function asks it for the next attempt and tells it how each one ended.

- ``classify``: what an attempt's ending means for the call and for a pause.
- ``shuffle``: ``simple-shuffle``, tiers by ``order`` and a weighted draw.
- ``plan``: the attempt plan of one call.
- ``health``: the health table, keyed by tenant, deployment and credential.
"""
