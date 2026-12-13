-- Rollback 0029: drop identity_documents
--
-- Data loss warning: every identity-document row is permanently deleted. The
-- files in the document bucket are not touched.

DROP TABLE IF EXISTS identity_documents;
