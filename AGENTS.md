# Apostle module

Read [OMC constitution](docs/OMC_CONSTITUTION.md) at the start of OMC work. Preserve the user's authority distinction: our workspace acts with Dimension Walker authority; company work acts with METAHUMO authority. For operating design or actions, follow [the operating model](docs/OMC_OPERATING_MODEL.md) and the actual owner's CLI contract. Importing company practices does not merge those authorities or replace either owner's rules.

At the start of OMC work, read [OMC operating principle](docs/OMC_OPERATING_PRINCIPLE.md) and apply it to the authorized task. It preserves the user's words separately from the AI-written operating guidance.

Read `APOSTLE_MODULE.json` before changing this module. Preserve the user canon, source documents, and AI interpretations as separate records; this module does not ratify new identity or role claims.

Find the owner checkout from the owner repository URL in the manifest, then read `docs/RESEARCH_WORKFLOW.md` there when accessible. Substantive research follows that workflow: search existing topics, record reuse/separation evidence, classify WHAT_IS/HOW_TO, and refresh the owner graph. Respect detached modules and their owners.

For resource monitoring, load balancing, tool acquisition or memory operations, read `docs/AI_OPERATIONS.md` and discover the current CLI state with `python3 cli.py ops catalog`. Use its bounded operations and preserve the existing native owner/admission boundaries.

HOH–OMC role boundary (user decision 2026-11-11): an OMC session commits only to this repository and an HOH session never edits it. Hand the other side the requirement, acceptance criteria and check IDs instead. The roles are the `RoleBoundary` nodes in `graph/development-plan.jsonld`; `scripts/hooks/pre-commit` (enabled with `git config core.hooksPath scripts/hooks`) refuses a cross-repository commit by an agent session. Use `--no-verify` only on the user's explicit instruction.
