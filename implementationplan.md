project: knotify-backend
last_updated: 2026-11-29 # phase 15 shipped — 17 stories merged on `feat/phase-15-core-features` branch; CI green end-to-end; detail in `implementationplan/phase-15-core-features.md`.

phases:

- phase: 0
  title: Pipeline smoke test
  file: implementationplan/phase-0-smoke-test.md
  ready: true
  done: true

- phase: 1
  title: Networking foundations
  file: implementationplan/phase-1-networking.md
  ready: true
  done: true

- phase: 2
  title: Data layer (Aurora + DynamoDB)
  file: implementationplan/phase-2-data-layer.md
  ready: true
  done: true

- phase: 3
  title: Lambda foundations
  file: implementationplan/phase-3-lambda-foundations.md
  ready: true
  done: true

- phase: 4
  title: Cognito
  file: implementationplan/phase-4-cognito.md
  ready: true
  done: true

- phase: 5
  title: API edge (HTTP API + CloudFront + WAF)
  file: implementationplan/phase-5-api-edge.md
  ready: true
  done: true

- phase: 6
  title: Profile, friends, bookmarks, blocks domain Lambdas
  file: implementationplan/phase-6-domain-lambdas.md
  ready: true
  done: true

- phase: 7
  title: Match and deck
  file: implementationplan/phase-7-match.md
  ready: true
  done: true

- phase: 8
  title: Chat (AppSync + DynamoDB Streams + push fan-out)
  file: implementationplan/phase-8-chat.md
  ready: true
  done: true

- phase: 9
  title: Account deletion (Step Functions, soft delete)
  file: implementationplan/phase-9-account-deletion.md
  ready: true
  done: true

- phase: 10
  title: Observability consolidation
  file: implementationplan/phase-10-observability.md
  ready: false
  done: true
  skipped: true  # SKIPPED by owner decision 2026-12-13 - not implemented

- phase: 11
  title: Pre-launch hardening
  file: implementationplan/phase-11-hardening.md
  ready: false
  done: true
  skipped: true  # SKIPPED by owner decision 2026-12-13 - not implemented

- phase: 14
  title: Supabase alternative to Aurora RDS and private VPC (dev cost reduction; prod-capable)
  file: implementationplan/phase-14-supabase-alternative.md
  ready: true
  done: true
  # Completed: dev runs on Supabase (use_supabase = true; Aurora torn down 2026-11-08). Index corrected 2026-12-13.

  # Motivation: October 2026 AWS bill was $207, of which Aurora + VPC = ~$167 (81%).

  # Mutually-exclusive Terraform flag use_supabase. Dev defaults to true (Aurora torn down 2026-11-08);

  # prod pinned false (safety) but architecturally symmetric so a future prod cutover is a

  # one-tfvar flip + data-migration PRD.

  # Full PRD: features/feature-1-supabase-alternative.md

  # Detailed TDD plan: features/feature-1-supabase-alternative-plan.md

  # Note: phase 13 (premium subscriptions) PRD file exists at implementationplan/phase-13-premium-subscriptions.md

  # but is not currently indexed here — pre-existing inconsistency, not introduced by this phase.

- phase: 15
  title: Core features — notifications, chat pagination, blocking inbound gate, filtering, deck shuffle, profile edit, S3 uploads
  file: implementationplan/phase-15-core-features.md
  ready: true
  done: true
  # Counterpart to knotify-frontend phase 17. Absorbs former phase 12 "S3 photos and uploads"
  # (which was never started) with the architectural reshape of two sex-partitioned buckets
  # instead of one. Also covers: filter schema + deck-Lambda filtering + deck shuffle + endless loop
  # (req #4, #5), push-device table + fan-out + notifications history (req #1), chat pagination
  # contract-lock test (req #2), block cascade correctness + can-request preflight (req #3),
  # profile PATCH immutable-field enforcement (req #6), S3 upload infra end-to-end (req #7).
  # Spec: knotify-frontend/docs/superpowers/specs/2026-11-27-phase-17-core-features-design.md

- phase: 16
  title: Major features — Google sign-in, real photos with blur/avatar privacy, ID documents, email sender, news, reels
  file: implementationplan/phase-16-major-features.md
  ready: true
  done: false
  # Counterpart to knotify-frontend phase 18.
