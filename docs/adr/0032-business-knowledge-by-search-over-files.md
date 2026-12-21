# 0032. Business knowledge is found by keyword search over files

- Status: Accepted (2026-12-18). Superseded by [0036](0036-embeddings-through-an-openai-compatible-endpoint.md) for the embedding model, and by [0040](0040-knowledge-on-with-hybrid-search.md) for the search method and the default
- Date: 2026-12-17

## Context

F22 and F23: the model should get the business definitions that matter for a question. The glossary of [ADR 0012](0012-semantic-layer-and-schema-linking.md) is sent whole with every prompt, which does not scale beyond a few terms.

The amounts are small. BIRD's hints, used for measuring, come to 8 to 73 per database with a median length of 103 characters.

## Options considered

1. **Keyword search (BM25) in memory, over one Markdown file per source.** No dependency, no service, and easy to explain why an entry was found. It misses entries that use different words for the same thing.
2. **Embeddings, compared in memory.** Finds entries by meaning. Needs an embedding model, and stored vectors that must be rebuilt when the file or model changes.
3. **PostgreSQL full-text search or pgvector.** Scales to large collections. Needs a place to write, while sqlwarden may only read the source and only insert into the audit log ([ADR 0009](0009-audit-log.md)). It finds nothing an in-memory comparison would miss: it is a store with an index for fast approximate search, which matters only for very large collections.
4. **Everything in the prompt.** No search, but cost grows with the collection and the useful entry is buried.
5. **Hybrid: both searches on every question, rankings merged** by reciprocal rank fusion (each entry scores 1/(60 + its rank) in each list, and the scores are added). An entry found by either method rises. Costs one embedding call per question, like option 2, and keyword search is free.

## Decision

Option 1, with options 2 and 5 as measured challengers.

**The test**, fixed here before any run. For the 107 tuning questions that have a hint, does the search return that question's hint?
- The number of entries returned is the smallest of 1, 3 and 5 that comes within 2 percentage points of the best of the three.
- The number is chosen with keyword search, and the three methods are compared at that number.
- A challenger replaces keyword search only if it finds the right hint on measurably more questions: exact McNemar test against keyword search, p < 0.025 for each of the two challengers, so that the chance of a false win stays at 5% ([ADR 0018](0018-comparing-evaluation-runs.md)).
- If both challengers pass, the one that finds more hints wins. On a tie, embeddings alone win, being one search instead of two.
- This needs no SQL model. It costs only the embedding calls.

**The embedding model** is Amazon Titan Text Embeddings V2 on Bedrock, called with the same API key as the chat models of [ADR 0035](0035-bedrock-models-and-version-2-measurements.md). A local model on Ollama was considered: it keeps text on the machine, but every user would have to install and run it. Bedrock's terms allow it to be labelled `no_training`, so a private source may use it if its data policy allows Bedrock. Titan is Amazon's own model, not sold through AWS Marketplace. M9's Bedrock check confirms that it can be called with the API key and is paid by the credit.

**Vectors are made once.** An entry's vector is saved in a cache file beside the knowledge file, ignored by git, keyed by the entry text's hash and the model's name. Only new or changed entries are embedded again. Each question is embedded once per request. Vectors are compared in memory.

**On by default** only if accuracy with retrieved knowledge is measurably better than with none, by [ADR 0026](0026-evaluation-model-and-follow-up-runs.md)'s rule.

**Trust.** Entries are labelled untrusted in the prompt.

**Files for the evaluation** are generated from BIRD's hints, in shuffled order, with neutral headings that carry no question number. They are not committed, like the other BIRD semantic files.

## Consequences

- A source with no knowledge file behaves as in version 1.
- BIRD's hints were written for their questions and share their wording, which favors keyword search. Real documents may not. The result says so, and the choice can be revisited.
- Knowledge text goes to the models in the source's chain, under its data policy.
- A source whose data policy does not allow Bedrock uses keyword search only (S21). If the embedding model is down, keyword search is used and the answer says so.
- A new user's knowledge files are embedded on first use. Caches cannot be shared, since each holds vectors of its own text.
- Collections of many thousands of entries would need option 3 and a new ADR. pgvector is listed as a stretch goal in the plan.
