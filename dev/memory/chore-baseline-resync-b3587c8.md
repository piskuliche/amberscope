# Re-sync the ATTMOS baseline

Re-syncs this repo's ATTMOS baseline (code profile) to claude-toolkit b3587c8e370816362d8169d13f7ecc08ea3ab577: the toolkit files that drifted from that pin are brought back to it by project-manager's `client/baseline-adopt.sh --resync` (ONBOARDING_BASELINE U4.4).

## Shipped

- `scripts/check-memory-capture.mjs`: copied (the toolkit's bytes and mode at the pin)
- `.github/workflows/memory-capture.yml`: copied (the toolkit's bytes and mode at the pin)

## Held as manual

Not changed, for a person to port:
- none

## Promotion candidates

- [none] nothing reusable this unit
