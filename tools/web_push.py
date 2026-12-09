"""Optional Web Push sender. Private subscription data travels over stdin, never argv/logs."""
import json
import logging
import os
import sys


def main():
    from pywebpush import webpush, WebPushException
    logging.disable(logging.CRITICAL)
    body = json.load(sys.stdin)
    results = {}
    for token, subscription in body["targets"].items():
        try:
            webpush(subscription_info=subscription, data=json.dumps(body["payload"]),
                    vapid_private_key=os.environ["PUSH_PRIVATE_KEY_FILE"],
                    vapid_claims={"sub": os.environ["PUSH_SUBJECT"]}, ttl=120, timeout=5,
                    headers={"Urgency": "high"})
            results[token] = "sent"
        except WebPushException as error:
            status = getattr(error.response, "status_code", None)
            results[token] = "expired" if status in (404, 410) else "failed"
        except Exception:
            results[token] = "failed"
    print(json.dumps({"results": results}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("Push helper could not run. Check its dependencies and private settings.", file=sys.stderr)
        sys.exit(1)
