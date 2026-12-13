-- Migration 0029: identity_documents
--
-- Story 16.F3.1 (phase 16, group A).
--
-- One row per identity document a user uploads for profile validation. The file
-- itself lives in the dedicated document bucket (key
-- <h>/Document/<document_id>.<pdf|jpg>); the row records where, what and when.
--   s3_key        final object key, set when the row is created
--   content_type  declared type, checked against the file's first bytes on completion
--   size_bytes    declared size; the complete step compares it with the real object
--   status        pending (presigned POST issued) -> uploaded (verified and moved)
--   uploaded_at   set when status becomes `uploaded`, NULL while pending
--
-- A user keeps at most one uploaded document: story 16.F3.2 deletes the earlier
-- one on completion, so no uniqueness is enforced here.
--
-- Grants follow 0026: app_user gets exactly the rights it needs; the Supabase
-- PostgREST roles (anon, authenticated, service_role) get none. RLS stays
-- disabled (grant-based, as in 0019).

CREATE TABLE identity_documents (
    document_id  UUID        PRIMARY KEY,
    user_id      UUID        NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
    s3_key       TEXT        NOT NULL,
    content_type TEXT        NOT NULL,
    size_bytes   BIGINT      NOT NULL,
    status       TEXT        NOT NULL DEFAULT 'pending',
    uploaded_at  TIMESTAMPTZ,
    CONSTRAINT identity_documents_status_check
        CHECK (status IN ('pending', 'uploaded')),
    CONSTRAINT identity_documents_content_type_check
        CHECK (content_type IN ('application/pdf', 'image/jpeg')),
    CONSTRAINT identity_documents_size_positive
        CHECK (size_bytes > 0),
    CONSTRAINT identity_documents_uploaded_at_when_uploaded
        CHECK ((status = 'uploaded') = (uploaded_at IS NOT NULL))
);

CREATE INDEX idx_identity_documents_user_id ON identity_documents (user_id);

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE identity_documents TO app_user;

DO $$
DECLARE
  r TEXT;
BEGIN
  FOREACH r IN ARRAY ARRAY['anon', 'authenticated', 'service_role'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('REVOKE ALL ON TABLE identity_documents FROM %I', r);
    END IF;
  END LOOP;
END $$;
