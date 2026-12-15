# SunoTo private source capture

This candidate captures the application data from Supabase project `mybjgljylmcweeprhhlw` and the radio media in `sunoto-radio`. Supabase Auth remains the identity authority. The serving Worker, app routes, DB bindings and Durable Objects remain outside this capture. It creates no replication slot and has no source mutation or cutover operation.

## Verified authority and prerequisites

GitHub repository `akshayanandraut/SunoTo` has ID `1345595016`, owner and dispatch actor ID `16624767`, and canonical branch `main`. The authenticated Actions configuration showed zero repository and environment secrets. Its serving Worker has `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, and `SUPABASE_SERVICE_ROLE_KEY` secret bindings. Those are serving API credentials. The SQL capture needs direct PostgreSQL authority for the read-only projection. The original project’s tracked Supavisor session endpoint is `aws-0-ap-northeast-1.pooler.supabase.com:5432`, with login `postgres.mybjgljylmcweeprhhlw` and database `postgres`. The connection verifies the TLS hostname, pinned trust bundle, PG17 primary system digest and timeline `00000002`, read-only repeatable-read isolation, and all 60 reviewed relation/column shapes. A changed timeline or source catalog requires requalification.

The source radio bucket is the serving Worker’s exact `RADIO_BUCKET` binding in Cloudflare account `d765117089c48868f64cd0d0c682732f`. No dedicated SunoTo archive bucket was observed. Before deployment, review the code at an exact revision, create a private `sunoto-private-capture` R2 bucket without public URLs or serving bindings, confirm its access and retention, and establish the `sunoto-private-capture` GitHub environment restricted to the reviewed main revision and approved operator. Supply credentials only within that environment. No product data or credentials should pass through GitHub artifacts, Issues, chat, or terminal logs.

| Protected names | Authority |
| --- | --- |
| `SUNOTO_SOURCE_DB_PASSWORD` | Exact original project PostgreSQL access with a reviewed read-only capture path |
| `SUNOTO_SOURCE_CA_PEM`, `SUNOTO_SOURCE_CA_SHA256` | Exact pooler TLS trust bundle and expected digest from the approved source configuration |
| `SUNOTO_RADIO_R2_KEY_ID`, `SUNOTO_RADIO_R2_SECRET` | Source bucket object list and read permission only |
| `SUNOTO_ARCHIVE_R2_KEY_ID`, `SUNOTO_ARCHIVE_R2_SECRET` | Separate destination bucket object write, list and readback permission only |

## Capture and evidence

The manually dispatched workflow accepts an exact reviewed revision and a fresh generation UUID. The PostgreSQL transaction captures typed-column CSV streams, exact per-table row counts, and Supabase Auth user IDs required for foreign-key reconciliation. A nonempty Supabase Storage catalog, source catalog change, R2 object or listing change, missing referenced radio object, conflicting destination key, or discrepant readback stops before the manifest is published. Existing R2 radio media uses an ETag-conditional fetch and SHA-256 readback. Radio inventory is checked before the database snapshot, before media transfer, and after transfer. The manifest records independent source observations rather than claiming a single distributed snapshot across PostgreSQL and R2.

Auth passwords, sessions, recovery material, Vault, platform credentials and provider configuration are outside the scope. Separate review is needed for retained free-form values in `app_config.value`, `admin_audit.before_value`, `admin_audit.after_value`, `wallet_ledger.metadata`, `platform_revenue_ledger.metadata`, and `profiles.avatar_url`. The reviewed projection preserves all 60 table identities, real rows and remaining typed fields, including the live-only `public.grasany_identity_links`. The immutable per-generation manifest records private counts, column sets, byte sizes and digests. A capture receipt proves that those bytes were read back from R2. Restore and application parity remain separate checks, and the lane does not move the product to D1.

The public repository's Actions output contains only state, generation UUID and manifest SHA-256. Credentials stay in environment-protected secret bindings and command environments. The capture uses a temporary private directory, uploads via fixed project and bucket endpoints, and deletes the temporary files at process exit. Preserve failed, unsealed uploads under their original generation for reconciliation. The next run requires a fresh generation whenever the source snapshot can have changed.

## Local verification

The standalone tests exercise exact typed source capture with a synthetic loopback PostgreSQL 17 instance, inventory drift and missing radio references, and lost conditional R2 PUT response reconciliation with a synthetic adapter. The native source test refuses a wrong system identity and checks that export excludes fixture password/token material. Hosted access and actual product capture have not been attempted.

[Supabase database connection modes](https://supabase.com/docs/guides/database/connecting-to-postgres) and [Cloudflare R2 conditional operations](https://developers.cloudflare.com/r2/api/s3/conditional-operations/).
