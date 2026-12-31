# heavy

Queues builds and test suites from every agent, so one runs at a time.

    heavy npm run build
    heavy sh -c 'npm run build && npm test'

Jobs run in the order they arrive, once 20 GB of disk is free, and `heavy` returns the job's own exit code.
If a job waits more than 30 minutes you get a notification.

Agents only use it if told to. The plugin tells Claude at the start of each session. For other agents, add this to `AGENTS.md`:

> Prefix app builds, full test suites and renders with `heavy`. Run it in the background with no timeout.

Settings (environment): `HEAVY_MIN_GB` (20), `HEAVY_ALERT_S` (1800).
