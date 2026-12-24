# Translation review ledgers (i18n/review.py)

One file per locale, `<locale>.json`, created by `python -m PE.i18n.review submit | approve | reject`. Append-only:
an event is never edited or removed. No ledger file exists yet — every translation is a machine DRAFT until a
designated language reviewer (and, for a protected message, a subject / legal reviewer) approves it. Designating the
reviewers is the Owner's decision (owner-decision register: OD-40). Engineering never records an approval in a
person's name; test-only approvals exist only in isolated test runs (`PE_I18N_TEST_MODE=1`, never production).
