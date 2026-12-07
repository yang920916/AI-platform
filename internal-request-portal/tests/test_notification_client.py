import unittest
from unittest.mock import patch

import notification_client


ITEM = {
    "id": 7,
    "request_no": "REQ-2026-0007",
    "title": "出貨提醒",
    "requester": "王小明",
    "requester_username": "E0001",
    "department": "業務部",
    "status": "待補資料",
    "supplement_note": "請補 Excel 範例",
}
AI_ITEM = {
    "id": 3,
    "application_no": "AI-2026-0003",
    "applicant_name": "王小明",
    "applicant_username": "E0001",
    "department": "業務部",
    "plan_label": "Claude Pro",
    "status_label": "待補件",
}


class NotificationClientTests(unittest.TestCase):
    def test_created_request_notifies_each_admin_except_submitter(self):
        with patch.object(notification_client, "_admin_usernames", return_value={"e0001", "a0001", "a0002"}), patch.object(
            notification_client, "_send", return_value=True
        ) as send:
            notification_client.notify_request_created(ITEM, "E0001")
        self.assertEqual(send.call_count, 2)
        self.assertEqual(
            {item.args[0]["username"] for item in send.call_args_list},
            {"a0001", "a0002"},
        )
        self.assertTrue(all(item.args[0]["target_path"] == "/?request=7" for item in send.call_args_list))

    def test_status_change_notifies_requester_with_note(self):
        with patch.object(notification_client, "_send", return_value=True) as send:
            notification_client.notify_status_changed(ITEM, "已送出", "2026-09-16T01:02:03+00:00")
        payload = send.call_args.args[0]
        self.assertEqual(payload["username"], "e0001")
        self.assertIn("已送出 → 待補資料", payload["message"])
        self.assertIn("請補 Excel 範例", payload["message"])

    def test_requester_reply_notifies_every_admin_except_the_sender(self):
        with patch.object(notification_client, "_admin_usernames", return_value={"a0001", "a0002", "e0001"}), \
                patch.object(notification_client, "_send", return_value=True) as send:
            notification_client.notify_requester_replied(ITEM, "E0001", 5, "範例如附", 2)
        payloads = [call.args[0] for call in send.call_args_list]
        self.assertEqual([p["username"] for p in payloads], ["a0001", "a0002"])
        self.assertEqual(payloads[0]["category"], "request_replied")
        self.assertIn("範例如附", payloads[0]["message"])
        self.assertIn("附 2 個檔案", payloads[0]["message"])
        self.assertEqual(payloads[0]["external_ref"], "request-replied:7:5:a0001")

    def test_requester_reply_with_only_files_still_has_a_readable_message(self):
        with patch.object(notification_client, "_admin_usernames", return_value={"a0001"}), \
                patch.object(notification_client, "_send", return_value=True) as send:
            notification_client.notify_requester_replied(ITEM, "E0001", 6, "", 1)
        self.assertEqual(send.call_args.args[0]["message"], "王小明 回覆了 REQ-2026-0007「出貨提醒」：（附 1 個檔案）")

    def test_status_change_includes_reply_for_any_status(self):
        item = {**ITEM, "status": "已列入排程", "supplement_note": "排在十月第二週"}
        with patch.object(notification_client, "_send", return_value=True) as send:
            notification_client.notify_status_changed(item, "評估中", "event", "排在十月第二週")
        message = send.call_args.args[0]["message"]
        self.assertIn("評估中 → 已列入排程", message)
        self.assertIn("管理部回覆：排在十月第二週", message)

    def test_status_change_does_not_repeat_an_old_reply(self):
        item = {**ITEM, "status": "已列入排程", "supplement_note": "先前的說明"}
        with patch.object(notification_client, "_send", return_value=True) as send:
            notification_client.notify_status_changed(item, "評估中", "event")
        self.assertNotIn("先前的說明", send.call_args.args[0]["message"])

    def test_reply_without_status_change_tells_requester_about_the_reply(self):
        item = {**ITEM, "status": "已列入排程", "supplement_note": "補充：預計十一月上線"}
        with patch.object(notification_client, "_send", return_value=True) as send:
            notification_client.notify_status_changed(item, "已列入排程", "event", "補充：預計十一月上線")
        message = send.call_args.args[0]["message"]
        self.assertIn("管理部有新的回覆", message)
        self.assertNotIn("→", message)
        self.assertIn("補充：預計十一月上線", message)

    def test_status_change_notifies_requester_even_when_requester_is_actor(self):
        with patch.object(notification_client, "_send", return_value=True) as send:
            notification_client.notify_status_changed(ITEM, "已送出", "event")
        self.assertEqual(send.call_args.args[0]["username"], "e0001")

    # ── 付費 AI 工具申請 ───────────────────────────────────────────

    def test_ai_application_submitted_notifies_each_admin_except_submitter(self):
        with patch.object(notification_client, "_admin_usernames", return_value={"e0001", "a0001", "a0002"}), \
                patch.object(notification_client, "_send", return_value=True) as send:
            notification_client.notify_ai_application_submitted(AI_ITEM, "E0001", 31, True)
        payloads = [call.args[0] for call in send.call_args_list]
        self.assertEqual([p["username"] for p in payloads], ["a0001", "a0002"])
        self.assertEqual(payloads[0]["target_path"], "/?ai=3")
        self.assertEqual(payloads[0]["external_ref"], "ai-application-submitted:3:31:a0001")
        self.assertIn("修改後重新送審付費 AI 工具申請「Claude Pro」", payloads[0]["message"])

    def test_ai_application_update_tells_the_applicant_status_and_explanation(self):
        with patch.object(notification_client, "_send", return_value=True) as send:
            notification_client.notify_ai_application_updated(AI_ITEM, 32, "請補充使用情境")
        payload = send.call_args.args[0]
        self.assertEqual((payload["username"], payload["external_ref"]), ("e0001", "ai-application-status:3:32"))
        self.assertIn("目前狀態：待補件", payload["message"])
        self.assertIn("管理部說明：請補充使用情境", payload["message"])

    def test_ai_applicant_reply_notifies_admins_even_with_only_a_file(self):
        with patch.object(notification_client, "_admin_usernames", return_value={"a0001", "e0001"}), \
                patch.object(notification_client, "_send", return_value=True) as send:
            notification_client.notify_ai_applicant_replied(AI_ITEM, "E0001", 9, "", True)
        payload = send.call_args.args[0]
        self.assertEqual(send.call_count, 1)
        self.assertEqual(payload["message"], "王小明 回覆了付費 AI 工具申請 AI-2026-0003：（附 1 個檔案）")
        self.assertEqual(payload["external_ref"], "ai-application-replied:3:9:a0001")

    def test_send_uses_oauth_client_credentials(self):
        with patch.object(notification_client, "_post_json", return_value={"notification_id": "id"}) as post:
            self.assertTrue(notification_client._send({
                "username": "e0001",
                "external_ref": "request-status:7:event",
                "category": "request_status",
                "title": "狀態更新",
                "message": "內容",
                "target_path": "/?request=7",
            }))
        body = post.call_args.args[1]
        self.assertEqual(body["client_id"], notification_client.CLIENT_ID)
        self.assertEqual(body["client_secret"], notification_client.CLIENT_SECRET)
        self.assertEqual(post.call_args.args[0], "/internal/notifications")


if __name__ == "__main__":
    unittest.main()
