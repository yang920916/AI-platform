-- Migration 0003: support central-iam's per-username login lockout check
-- (counts recent failed "login" events per username on every login attempt).

CREATE INDEX idx_iam_audit_login_lockout ON iam.audit_logs(username, event, created_at DESC);
