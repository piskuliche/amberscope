# fix-rbfe-ligands-review — worker memory (review fix for PR #52)

`GraftScopeAnalysis` refuses to pick default ligands when only some production nodes carry a role.

## Shipped
- EDIT `src/amberscope/grafts.py` — `_default_ligands` raises `AttachmentError` when role-less production nodes sit beside ones with a role, instead of dropping the role-less ones and treating the flow as RBFE
- test `tests/test_grafts.py` — one test

## Gotchas & decisions
- CBFE production carries `BOTH`, `SRC` and `DST` together, so "more than one role" must stay the CBFE refusal. Only a missing role beside a present one is the new case; no amberstudio flow produces it.
- Not changed: a unit whose uploader did not complete with an empty failure ledger is still kept. `test_the_reap_needs_a_completed_uploader_even_when_the_listing_is_complete` pins that: the unit is returned with `published_verified` false and its local output kept.

## Validation
- See the PR body.

## Promotion candidates
- [none] nothing reusable beyond the fix itself
