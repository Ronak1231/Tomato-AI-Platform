-- Marks a database as disposable for the integration tests, which downgrade and migrate it.
-- compose.test.yaml runs this once, when the test database is first created.
-- Never run it against a database that holds data you want to keep.
\set ON_ERROR_STOP on
\getenv stack TAP_COMPOSE_PROJECT

CREATE SCHEMA tap_identity;
CREATE TABLE tap_identity.stack (name text NOT NULL);
INSERT INTO tap_identity.stack (name) VALUES (:'stack');
