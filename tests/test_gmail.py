from backend.gmail import normalize_gmail_message


def test_gmail_message_normalization_decodes_plain_text_and_headers() -> None:
    message = {
        "id": "message-1",
        "threadId": "thread-1",
        "labelIds": ["INBOX"],
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "Subject", "value": "Deployment update"},
                {"name": "From", "value": "Alice <alice@example.com>"},
                {"name": "Date", "value": "Sat, 29 Nov 2026 10:00:00 +0530"},
            ],
            "parts": [
                {
                    "mimeType": "text/plain",
                    "body": {
                        "data": "VGhlIHJlcG9ydCBpcyBkdWUgdG9tb3Jyb3cu"
                    },
                }
            ],
        },
    }

    normalized = normalize_gmail_message(message)

    assert normalized["gmail_message_id"] == "message-1"
    assert normalized["subject"] == "Deployment update"
    assert normalized["sender"] == "Alice <alice@example.com>"
    assert normalized["body"] == "The report is due tomorrow."
