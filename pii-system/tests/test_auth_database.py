def test_user_crud_and_session_revocation(pii_db):
    database = pii_db.IAMDatabase()
    user = database.upsert_app_user("iam-sub-alice", "alice", "Alice")
    assert user["role"] == "user"

    session_id = database.create_session(user["id"], 4_102_444_800)
    assert database.valid_session(session_id, user["id"], 1)

    database.revoke_session(session_id)
    assert not database.valid_session(session_id, user["id"], 1)
