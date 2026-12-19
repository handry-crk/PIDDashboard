"""Web Push: notifications straight to the phone/laptop where a member turned them on. No WhatsApp, no third-party account."""
import json
import os
import threading

from . import config, domain as D
from .config import log
from .db import get_db, clean_all


def _send(sub, payload, key):  # replaced in tests
    from pywebpush import webpush
    return webpush(subscription_info=sub, data=payload, vapid_private_key=key,
                   vapid_claims={"sub": "mailto:" + (config.SMTP_FROM or "pid@crkgroup.app")}, ttl=86400, timeout=10)


def keys():
    """VAPID key pair, created once and kept in the database (never sent to the browser except the public half)."""
    db = get_db()
    k = db.pushkeys.find_one({"id": "vapid"})
    if k:
        return k["public"], k["private"]
    from py_vapid import Vapid01, b64urlencode
    from cryptography.hazmat.primitives import serialization as ser
    v = Vapid01()
    v.generate_keys()
    pub = b64urlencode(v.public_key.public_bytes(ser.Encoding.X962, ser.PublicFormat.UncompressedPoint))
    priv = b64urlencode(v.private_key.private_numbers().private_value.to_bytes(32, "big"))
    db.pushkeys.insert_one({"id": "vapid", "public": pub, "private": priv, "createdAt": D.now_utc_iso()})
    return pub, priv


def subscribe(member_id, sub, ua=""):
    ep = (sub or {}).get("endpoint") or ""
    k = (sub or {}).get("keys") or {}
    if not ep.startswith("https://") or not k.get("p256dh") or not k.get("auth"):
        raise ValueError("Data langganan notifikasi tidak valid")
    get_db().pushsubs.update_one({"endpoint": ep}, {"$set": {
        "endpoint": ep, "keys": {"p256dh": k["p256dh"], "auth": k["auth"]}, "memberId": member_id,
        "ua": (ua or "")[:160], "createdAt": D.now_utc_iso()}}, upsert=True)


def unsubscribe(member_id, endpoint):
    get_db().pushsubs.delete_many({"memberId": member_id, "endpoint": endpoint})


def count(member_id):
    return get_db().pushsubs.count_documents({"memberId": member_id})


def send(member_ids, title, body, url="/"):
    """Send to every device of these members. Returns how many devices accepted it; never raises."""
    db = get_db()
    subs = clean_all(db.pushsubs.find({"memberId": {"$in": [m for m in set(member_ids) if m]}}))
    if not subs:
        return 0
    _, priv = keys()
    payload = json.dumps({"title": title, "body": body[:240], "url": url})
    ok = 0
    for s in subs:
        try:
            _send({"endpoint": s["endpoint"], "keys": s["keys"]}, payload, priv)
            ok += 1
        except Exception as e:
            code = getattr(getattr(e, "response", None), "status_code", None)
            if code in (404, 410):  # the device removed the subscription
                db.pushsubs.delete_one({"endpoint": s["endpoint"]})
            log.info("Push tidak terkirim (%s): %s", code, str(e)[:120])
    return ok


def send_async(member_ids, title, body, url="/"):
    if os.getenv("WA_SYNC") == "1":
        return send(member_ids, title, body, url)
    threading.Thread(target=send, args=(member_ids, title, body, url), daemon=True).start()


def approvers():
    """PID Head and Admins: the people who approve registrations, PIN resets and decisions."""
    return [m["id"] for m in clean_all(get_db().members.find({"active": True}))
            if m.get("role") == "pid_head" or m.get("isAdmin")]
