# Uniflow IMS Frontend

The React frontend for Uniflow IMS v0.2.0 provides inventory, purchasing, reporting, administration, and offline synchronization interfaces.

## Stack

React 19, TypeScript, Vite, Tailwind CSS, TanStack Query, and Dexie for IndexedDB persistence.

## Local Development

Complete the backend and environment setup in the [deployment runbook](../docs/deployment.md). Start the Django development server on port 8000.

Run these commands from the `frontend` directory.

```sh
npm ci
npm run dev
```

Open [the local frontend](http://localhost:5173). Vite proxies `/api` requests to `http://127.0.0.1:8000` by default. Set `VITE_PROXY_TARGET` in the environment before starting Vite to use another backend address.

## Checks and Build

```sh
npm run lint
npm run build
npm run preview
```

The build runs TypeScript checks and writes production assets to `dist`. The preview command serves the built frontend locally. Follow the deployment runbook to configure API routing for production hosting.

## Version and Documentation

The package version in `package.json` and the root package metadata in `package-lock.json` track the application release. The UI displays `APP_VERSION` from `src/lib/constants.ts`.

See the [project overview](../README.md), [changelog](../CHANGELOG.md), [API contract](../docs/api-contract.md), and [offline synchronization protocol](../docs/offline-sync.md) for shared behavior and release details.
