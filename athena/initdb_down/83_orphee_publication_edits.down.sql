-- Rollback of 83_orphee_publication_edits.sql. Run it BY HAND.
-- WARNING: deletes the publication texts edited by users and their history; the original proposal
-- (orphee_clipper_moments) is not touched.
DROP TABLE IF EXISTS orphee_clipper_moment_publication;
