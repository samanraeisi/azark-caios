# AZARK Haven Mobile Prototype

Haven is a React Native prototype for local, on-device chat. The repository does not include GGUF weights, and the application intentionally starts with no approved model configured.

## Model integrity contract

The pinned allowlist is `src/core/llm/modelManifest.ts`. Before any model can be initialized, its manifest entry must specify:

- A stable model ID and a basename ending in `.gguf`.
- An exact 64-character lowercase SHA-256 digest verified from a trusted artifact.
- A source of `app_document` or `android_asset`.

`app_document` accepts only the exact file under the app's private document directory. `android_asset` is Android-only and is copied from the APK asset into that directory. The copied or provisioned file is hashed with SHA-256 immediately before `llama.rn` loads it. Missing entries, missing or malformed digests, unsupported sources, missing files, paths outside the app directory, and digest mismatches fail closed. No URL or untrusted runtime manifest is accepted.

Do not add model weights to Git. To enable a model, review its provenance and checksum, then add a pinned entry to the source-controlled manifest and provision the matching artifact through the declared local source. Until then, the app reports that the model is unconfigured and keeps chat disabled.

## Development checks

Use the committed lockfile:

```sh
npm ci
npm test -- --runInBand
npm run lint
npx tsc --noEmit
```

Android and iOS builds require their respective native toolchains. This prototype does not claim production-ready mobile model delivery or certified on-device security.
