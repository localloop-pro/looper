looper#280: `/health` stays green on an empty database, so it can't show that a
redeploy lost data. Check the `/app/data` volume and compare business and pin
counts before and after every redeploy (backup runbook §0). If the volume is
missing, copy a backup off the container before adding one.
