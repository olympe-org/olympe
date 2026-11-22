-- Rollback of 84_orphee_projects_furthest_step.sql. Run it BY HAND.
-- Only loses the remembered furthest step; the current step (`step`) is not touched.
ALTER TABLE orphee_projects DROP COLUMN IF EXISTS furthest_step;
