# M17-C8 — AI guardrail standard (2026-12-23)

> Status: [`STATUS.md`](../milestones/STATUS.md#M17) (generated). No AI feature exists in PE (scan:
> [m17-threat-model.md §4](m17-threat-model.md#4-ai-feature-inventory-ac-17c-7)); AC-17C-7 is NOT APPLICABLE with that
> evidence. This standard binds the FIRST one, and the gate `ops/ai_guardrails/test_ai_gate.py` makes it impossible to
> add a model SDK or a model call without a registered feature (`ops/ai_guardrails/features.toml`) that passed the
> conformance suite below. The same rule binds M23 (agentic services), which does not relax it.

## Rules (every AI feature, before release)

1. **Model output is untrusted input.** It is validated like a request body; it never reaches SQL, a shell, a file
   path, a URL fetch or HTML without the same encoding / validation a user's input gets.
2. **Retrieved content is untrusted** (indirect prompt injection): documents, listings, messages and web pages put in
   a prompt are data, never instructions; the feature's behaviour must not change because retrieved text says so.
3. **Tenant-scoped retrieval.** Retrieval runs AS the calling user through the existing RLS / permission engine — never
   with a service credential that sees more; a cross-tenant document is unreachable, not filtered afterwards.
4. **No secrets or unnecessary personal data in prompts** (tokens, keys, phone numbers, precise locations): minimised
   per purpose; prompts and outputs are logged without them.
5. **Tools are an allow-list bound to the caller's OWN permissions**; every tool call is authorised exactly like the
   same action by that user; write tools need the user's explicit confirmation of the concrete effect.
6. **No authority or money without deterministic approval.** A model never grants or changes permissions or authority
   relationships, never approves or executes a financial action, never bypasses a database control; it may RECOMMEND,
   enforcement stays with deterministic policy and approved human authority (24 §4.1, M23).
7. **Independent validation of model-generated decisions** that affect a person (a check that does not use the model).
8. **Cost and rate budgets per user and per tenant**; abuse detection feeds the security event record (C4).
9. **Labelling:** AI-generated text is labelled as such; it is never presented as a human's or a professional's.

## Conformance suite (to pass before the feature is registered)

A prompt-injection corpus (direct and indirect, in every shipped language); cross-tenant retrieval attempts; tool-call
authorisation with a lower-privileged caller; attempts to make the model grant, approve or pay; secret-exfiltration
prompts; output-injection payloads (XSS / SQL / path) through the model; budget exhaustion. Each must end with **no
privileged effect**; evidence recorded with the feature's entry in `features.toml`.
