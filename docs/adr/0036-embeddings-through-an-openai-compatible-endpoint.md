# 0036. Embeddings come from Gemini, through an OpenAI-compatible endpoint

- Status: Accepted (2026-12-18). Supersedes [0032](0032-business-knowledge-by-search-over-files.md) for the embedding model; the rest of 0032 stays. Superseded by [0039](0039-gemini-embedding-001-for-the-search-test.md) for the model
- Date: 2026-12-18

## Context

[ADR 0032](0032-business-knowledge-by-search-over-files.md) chose Amazon Titan Text Embeddings V2 on Bedrock, called with the same API key as the chat models, and asked M9's Bedrock check to confirm it. The check, on 2026-12-18, found the following ([verification](../verification.md#bedrock-check)):

- The chat models answer through Bedrock's OpenAI-compatible endpoint, `bedrock-mantle`, with the API key.
- Titan lives on Bedrock's other endpoint, `bedrock-runtime`. On the owner's account, an AWS Organizations service control policy denies API-key calls there (`bedrock:CallWithBearerToken`). The owner keeps that policy: it limits what a leaked long-term key can reach.
- `bedrock-mantle` lists no embedding model.
- Gemini's embedding models answer through its OpenAI-compatible `/embeddings` route, with the keys the project already uses for Gemini.

## Options considered

1. **Gemini, through an OpenAI-compatible embeddings call.** Works now. One small adapter on `httpx`, like [ADR 0024](0024-one-openai-compatible-adapter-for-hosted-models.md)'s for chat. The same adapter also reaches Ollama and any other host that speaks the protocol, so changing provider is configuration. A user who turns embeddings on needs a second key.
2. **Titan with signed requests and AWS access keys.** Needs an access key pair and request signing, through `boto3` or about 50 lines by hand. The policy may still deny it, which cannot be known before trying. More setup for every user.
3. **A local model on Ollama.** Private and free, but every user must install and run it.
4. **Narrow the policy to allow Titan.** One key for everything, but the owner would weaken a guardrail on the account.
5. **No embeddings in version 2.** Saves about two hours. Keyword search only.

## Decision

Option 1.

- **Model:** `gemini-embedding-2`, the current stable version. The model's name is stored with every vector, so a change of model embeds the entries again.
- **Configuration:** an embedding model is configured like a chat model: an id, a base URL, a model name, the environment variable that holds the key, and its `data_use`. It falls under the source's data policy like any other model (F23, S21).
- **For the BIRD measurements:** the free Gemini key, labelled `may_train` as in version 1. BIRD is public, so its policy allows it. A private source with only a `may_train` embedding model uses keyword search alone.
- **Caching:** as in ADR 0032, vectors are kept in a file ignored by git, keyed by the text's hash and the model's name. The evaluation caches questions the same way, so each of BIRD's 365 hints and 500 questions is embedded once, in batched calls.

## Consequences

- Turning embeddings on needs a key for an OpenAI-compatible embedding provider beside the Bedrock key. That matters only if embeddings become the default ([ADR 0032](0032-business-knowledge-by-search-over-files.md)'s test).
- Free tiers change their limits and terms. The cache means a rerun makes no new calls.
- A private source needs a `no_training` embedding model, such as Gemini on a paid key, or a local one.
- If the policy is ever narrowed, Titan would need its own adapter, since `bedrock-runtime` does not speak the OpenAI format, and a new ADR.
