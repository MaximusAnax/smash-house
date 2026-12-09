"""Optional Web Push sender. Private subscription data travels over stdin, never argv/logs."""
import json
import logging
import os
import re
import sys
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, build_opener


def signed(base, endpoint, cache):
    """Ask the local signer for this push service's header. The key itself never comes here."""
    url = urlsplit(endpoint)
    audience = url.scheme + "://" + url.netloc
    if audience not in cache:
        opener = build_opener(ProxyHandler({}))
        with opener.open(base.rstrip("/") + "/sign?" + urlencode({"aud": audience}), timeout=3) as response:
            cache[audience] = json.load(response)["authorization"]
    return cache[audience]


def main():
    from pywebpush import webpush, WebPushException
    logging.disable(logging.CRITICAL)
    body = json.load(sys.stdin)
    signer = os.environ.get("PUSH_SIGNER_URL", "")
    if signer and not re.fullmatch(r"http://127\.0\.0\.1:\d{2,5}", signer):
        raise ValueError("PUSH_SIGNER_URL must be a signer on this machine")
    results, cache = {}, {}
    for token, subscription in body["targets"].items():
        try:
            if signer:
                webpush(subscription_info=subscription, data=json.dumps(body["payload"]), ttl=120, timeout=5,
                        headers={"Urgency": "high", "Authorization": signed(signer, subscription["endpoint"], cache)})
                results[token] = "sent"
                continue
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
