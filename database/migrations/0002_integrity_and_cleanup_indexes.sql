-- Migration 0002: enforce boolean-like values and speed up expiry cleanup.

ALTER TABLE iam.users
    ADD CONSTRAINT ck_iam_users_active CHECK (active IN (0, 1));
ALTER TABLE iam.audit_logs
    ADD CONSTRAINT ck_iam_audit_success CHECK (success IN (0, 1));
ALTER TABLE pii.app_users
    ADD CONSTRAINT ck_pii_users_active CHECK (is_active IN (0, 1));

CREATE UNIQUE INDEX idx_iam_users_username_lower ON iam.users (lower(username));
CREATE INDEX idx_iam_sessions_expires ON iam.sessions(expires_at);
CREATE INDEX idx_iam_authz_codes_expires ON iam.authorization_codes(expires_at);
CREATE INDEX idx_iam_password_reset_expires ON iam.password_reset_tokens(expires_at);
CREATE INDEX idx_pii_sessions_expires ON pii.app_sessions(expires_at);
