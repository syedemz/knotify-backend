-- Rollback for migration 0025: revoke DELETE on siblings from app_user
REVOKE DELETE ON TABLE siblings FROM app_user;
