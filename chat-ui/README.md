# Peach PipelineChat

A single embeddable React conversation panel for the Peach generation workflow.
See [module guide](../docs/chat-module.md) for API, hosting and integration.

```sh
npm ci
npm run dev
npm test
npm run build
npx playwright install chromium
npm run test:e2e
```

Run `./start-chat.sh` from the repository root to start both the demo frontend and
backend. Alternatively, start `uv run python -m chat_backend` separately.
The parent container supplies dimensions; the component supplies chat UI only.
