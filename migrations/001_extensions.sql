-- migrate:up
-- citext: case-insensitive email uniqueness (users.email, Milestone 1).
-- citext is a trusted extension, so the database owner can create it.
CREATE EXTENSION IF NOT EXISTS citext;

-- migrate:down
DROP EXTENSION IF EXISTS citext;
