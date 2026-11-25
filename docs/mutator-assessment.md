# Semantic value assessment before mutator code generation

Step 4 selects packet types, then dispatches up to 12 packet-local workers by default
(configurable with `LLM_PEACH_MUTATOR_WORKERS`).
Each worker performs these stages in order:

1. A read-only packet agent assesses the DSL candidate fields against the
   structural value for Add/Remove/Repeat and random mutation coverage gaps for
   Mutate. All field-operation pairs are reviewed in one batch, with an independent
   keep/skip decision and a brief reason for each pair.
2. The host validates a complete JSON decision for every candidate field-operation pair and
   saves `<Packet>Mutators.assessment.json` next to the managed sources.
3. The host generates `.g.cs` and its manifest entry only for retained operations.
4. A semantic agent implements the retained interfaces using the accepted
   reasons, then the host compiles and repairs the packet.

Add implementations generate multiple legal values or complete content
configurations and randomly select one on each invocation. A single legal
configuration is allowed only when required by the DSL or protocol, with a brief
code comment explaining the constraint. Mutate implementations may update
necessary related fields in the same runtime packet to maintain protocol
dependencies, while preserving unrelated fields and bits and respecting
DSL/SDK-managed relationships. These rules also apply during validation repairs.

The criterion is:

- Add, Remove, Repeat: retain useful protocol-level structural changes. Skip
  overly fine-grained implementation wrappers and redundant structural operations.
  Ordinary random coverage and nesting depth alone are not reasons to skip.
- Mutate: retain semantic values or cross-field relationships that ordinary random
  mutation does not effectively cover.

For example, an optional command argument with meaningful present/absent behavior
merits Add and Remove even when a random Choice switch exists. Add initializes
complete valid content; a child-value Mutate does not replace it.

Assessment does not estimate budgets, run fuzzing or change validator iteration
counts. It does not require long scenario or evidence lists. The prompt gives
a short random-baseline summary; agents read DSL modules and search the RFC
only as needed.

To reduce token use, candidate field-operation pairs share a packet path prefix and have numeric ids.
The response is compact JSON: `{"decisions": [[0, true, "brief reason"], ...]}`.
The host maps ids back to exact paths and saves readable decisions containing
the path, operation, `generate` and reason (report version 2). Operations for the
same field can be retained or omitted independently. Legacy version 1 reports
remain readable when reusing existing outputs. Duplicate, missing or invalid ids/decisions
are rejected; the agent gets at most one correction call. No sources are
prepared when assessment remains invalid. The implementation prompt receives
only retained-operation reasons, without rereading the full assessment report.

The packet worker exists before assessment, so reports and source permissions
remain packet-scoped. Assessment agents cannot write source files or invoke the
compiler. Semantic agents can edit only their packet's `.semantic.cs`.

An all-skipped decision is valid: the packet produces an empty managed contract
and no semantic generation call. It does not change the DSL's mutability or the
ordinary random mutators. Existing outputs explicitly reused by the user are
not reassessed; regenerating a packet runs assessment again.

The saved report is an auditable planning judgment, not evidence of measured
coverage. Later contribution tests can revise a decision. The candidate DSL
plan remains available via `core.mutator_codegen plan`; the active manifest
records only the accepted generated classes.
