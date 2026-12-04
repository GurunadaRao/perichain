# PeriChain web client

A single sign-in page built with Vite and React 18 in JavaScript.

## Run

Start the backend on port 8000, then:

```
cd web
npm install
npm run dev
```

Open the URL printed by Vite. Build with `npm run build`.

## Configuration

Copy `.env.example` to `.env` if you need to change the API origin. `VITE_API_BASE_URL` defaults to an empty value, which sends requests to the same origin as the page.

The Vite dev server proxies `/api` to `http://localhost:8000`. The proxy exists because the backend currently registers no CORS middleware, so a browser cannot call the API directly across origins. Changing `VITE_API_BASE_URL` to another origin bypasses the proxy and requires CORS on the backend.

## Behaviour

Access and refresh tokens are held in memory only, so a page reload returns to the sign-in page; this is deliberate to avoid persisting credentials in browser storage. Every successful refresh overwrites the stored refresh token with the one returned by the API. Concurrent 401 responses share one refresh request, and a protected call retries once at most. Sign out posts to `/api/v1/auth/logout` with the access token and clears local state whatever the server returns.

## Confirmed API contract

Requests and responses use the field names below, taken from the backend source.

- `POST /api/v1/auth/login` request: `email`, `password`. Response: `access_token`, `refresh_token`, `token_type`, `expires_in`, `user`.
- `POST /api/v1/auth/refresh` request: `refresh_token`. Response: the same fields as login, with a new `refresh_token`.
- `POST /api/v1/auth/logout` requires an `Authorization: Bearer` header and accepts an optional body field `refresh_token`. Response: 204 with no body.
- `GET /api/v1/auth/me` requires an `Authorization: Bearer` header. Response: `user_id`, `tenant_id`, `email`, `full_name`, `role`, `status`, `verification_status`, `phone_number`, `country`, `can_transact`.
- `expires_in` is an integer number of seconds.
- Errors use `error.code`, `error.message`, `error.correlation_id`, `error.timestamp`, and `error.details` with `field` and `issue` entries.

The API does not return `is_email_verified` or `is_phone_verified`. The account view derives the unverified-channel line from `verification_status`, `status`, and `can_transact` instead.

## Scope

Sign-in, account view, and sign out only. There is no registration, OTP, or routing in this client.
