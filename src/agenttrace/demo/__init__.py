"""The public read-only demo (M6.2): an approved dataset, a trusted one-off seeder, startup
verification of the database and its role, and the public server.

  allowlist  the explicit directory-and-digest list of the only evidence the demo may hold
  seed       validates every approved directory, then imports it into an EMPTY database
  roles      creates the SELECT-only role the public API connects with
  verify     startup checks: role privileges, approved-data invariants, recorded manifest
  server     same-origin public app: API under /api, built frontend, headers, concurrency cap

Nothing here runs an agent or calls a provider. Local development never imports this package.
See docs/public-demo.md.
"""
