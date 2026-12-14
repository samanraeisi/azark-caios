# AZARK Operator Console

The Next.js application is the browser-based local operator console for AZARK. Its server-side BFF communicates with the backend and keeps backend credentials out of browser code. Protected operations fail closed until the configured owner has authenticated.

## Requirements and local development

Use the Node.js version supported by the committed lockfile and install dependencies with `npm ci`:

```sh
npm ci
npm run dev
```

By default, the development console is served on `http://localhost:3000`. Configure backend connectivity and owner authentication using the supported `AZARK_*` environment variables; never commit credentials or session secrets.

## Checks

```sh
npm test
npm run typecheck
npm run lint
npm run build
```

The console includes chat, status, memory, graph, operator, and governance views. A visible interface does not imply that a connected backend feature is enabled or production-ready.

For the API and security model, see the [backend guide](../../backend/azark_backend/README.md) and [security policy](../../SECURITY.md).
