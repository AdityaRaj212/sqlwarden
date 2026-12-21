# 0040. Knowledge is on by default, found by hybrid search with gemini-embedding-2

- Status: Accepted (2026-12-21)
- Date: 2026-12-21

## Context

M10 measured business knowledge on BIRD ([verification](../verification.md#search-test)):

- **Search test.** Keyword search found the right hint in the top 5 for 89 of 107 tuning questions. The best challenger, hybrid search with `gemini-embedding-2`, found 96 (9 against 2, p = 0.065). Under [ADR 0039](0039-gemini-embedding-001-for-the-search-test.md)'s threshold of p < 0.0083, no challenger won.
- **Runs A, B and C.** Knowledge made no measurable difference to correct answers (second look, p = 0.67). Even BIRD's hint handed over directly (run A) did not measurably beat no hints. By [ADR 0026](0026-evaluation-model-and-follow-up-runs.md)'s rule, as [ADR 0035](0035-bedrock-models-and-version-2-measurements.md) applies it, knowledge would stay off and keyword search would be the method.

The owner decided otherwise on 2026-12-21, for reasons BIRD cannot measure:

- BIRD is a weak test for knowledge. Version 1's semantic layer already explains its schemas, its hints are short and close to the questions' wording, and its answer key is strict. A company's own terms, such as "active customer", are decisions no schema shows.
- The knowledge file is itself the opt-in. A source without one is unaffected, so "on" only changes sources whose owners wrote notes for the model.
- On BIRD, knowledge did no measurable harm, for about 500 more prompt tokens per question.
- Hybrid search found the most hints, and the gap was in its favour on every count, if not measured.

## Options considered

1. **Follow the rule:** knowledge off, keyword search. What the measurements support; a team that writes a file must also turn on a setting.
2. **Knowledge on, keyword search.** The file is the opt-in; no embedding provider needed.
3. **Knowledge on, hybrid search with `gemini-embedding-2`,** falling back to keyword search when no embedding model is allowed or the call fails. Best measured retrieval on BIRD, not measurably so; an embedding call on each question.
4. **Hybrid as an opt-in setting, keyword by default.** Builds the code, changes no default.

## Decision

Option 3, the owner's decision, against the rule's result.

- **`agent.knowledge` is on by default.**
- **`agent.knowledge_search: hybrid` by default**, with `keyword` as the other choice. Hybrid merges the keyword ranking and the embedding ranking by reciprocal rank fusion, exactly as the search test measured it.
- **Embedding model: `google/gemini-embedding-2` through OpenRouter**, configured in a new `embedding` section like a chat model: base URL, model, the environment variable holding the key, and `data_use`. Through OpenRouter it is labelled `may_train`, as version 1's OpenRouter models are.
- **Data policy (S21).** The embedding model sees the question and the knowledge entries, so it obeys the same rule as the chat chain ([ADR 0011](0011-data-policy-and-sample-values.md)): a `may_train` model only for a public source or one with `allow_may_train`. A source it is not allowed for uses keyword search, and the embedding model is never called for it.
- **Keyword search is the fallback, never an error.** No `embedding` section, a missing key, a blocked model, a timeout (10 s by default) or any failed call: the request goes on with keyword search. The audit event names the method used and why hybrid was not.
- **Caching.** Entry vectors are cached on disk beside the knowledge file (`<source>.knowledge.vectors.json`), keyed by model and text, so each entry is embedded once. Questions are embedded on each request and never written to disk.
- **Embedding calls do not count** towards the request's model-call limits: they are one small call per question, with their own timeout.

## Consequences

- The documentation must say plainly that knowledge and hybrid search were not shown to help on BIRD, and that they are on by the owner's choice.
- M12's held-out run of version 2's final setup is now made with knowledge and hybrid search, so the 350 held-out questions measure them, with more power than the 150 tuning questions.
- M11's run D (with the reviewer) is compared with a run of this setup on the tuning questions, made in M10.
- A public source with a knowledge file needs an OpenRouter key for hybrid search; without one it quietly uses keyword search. A private source needs a `no_training` or `local` embedding model, such as one on a local Ollama server, to use hybrid search.
- Each question with knowledge makes one embedding call, and one more if a knowledge entry changed. The cost is a small fraction of the chat calls.
- pgvector stays a stretch goal: the vectors live in a file and are compared in memory.
