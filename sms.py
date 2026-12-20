"""Twilio SMS delivery for the single configured phone. Never log provider responses."""

import base64
import http.client
import json
import re
import time
from urllib.parse import urlencode

import cloud

KEY = ["-s", "local.saunabar.sms.v1", "-a", "sender"]
NAMES = ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM_NUMBER")
PHONE = r"\+[1-9][0-9]{7,14}"
STATES = (
    "accepted",
    "scheduled",
    "queued",
    "sending",
    "sent",
    "delivered",
    "failed",
    "undelivered",
    "canceled",
)


def load():
    data = cloud.security("find-generic-password", *KEY, "-w")
    return validate_keys(json.loads(base64.b64decode(data, validate=True)))


def validate_keys(values):
    sid, token, sender = values
    if (
        not re.fullmatch("AC[0-9a-fA-F]{32}", sid)
        or not re.fullmatch("[0-9a-fA-F]{32}", token)
        or not re.fullmatch(PHONE, sender)
    ):
        raise cloud.Problem("Check the Twilio sender configuration.")
    return sid, token, sender


def call(keys, path, data=None):
    sid, token, _ = keys
    auth = base64.b64encode((sid + ":" + token).encode()).decode()
    c = http.client.HTTPSConnection("api.twilio.com", timeout=12)
    try:
        c.request(
            "POST" if data else "GET",
            "/2010-04-01/Accounts/" + sid + "/" + path,
            body=urlencode(data).encode() if data else None,
            headers={
                "Authorization": "Basic " + auth,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        r = c.getresponse()
        obj = json.loads(r.read(1 << 20))
        if r.status not in (200, 201) or not isinstance(obj, dict):
            raise cloud.Problem("Twilio did not accept the request.")
        return obj
    except (ValueError, OSError, http.client.HTTPException):
        raise cloud.Problem("Cannot confirm the Twilio response.") from None
    finally:
        c.close()


def configure(values):
    keys = validate_keys(values)
    rows = call(keys, "IncomingPhoneNumbers.json?" + urlencode({"PhoneNumber": keys[2]}))
    if not any(
        r.get("account_sid") == keys[0]
        and r.get("phone_number") == keys[2]
        and (r.get("capabilities", {}).get("sms") or r.get("capabilities", {}).get("SMS"))
        for r in rows.get("incoming_phone_numbers", [])
    ):
        raise cloud.Problem("Twilio could not verify the SMS sender.")
    encoded = base64.b64encode(json.dumps(keys).encode())
    cloud.security(
        "-i", stdin=("add-generic-password -U " + " ".join(KEY) + " -w ").encode() + encoded + b"\n"
    )
    if keys != load():
        raise cloud.Problem("Twilio Keychain check failed.")


def prepare(text):
    # Use one GSM-7 segment, including for the cost and forecast messages.
    text = text.replace("·", "-").replace("°C", " C").replace("~", "approx. ").replace("’", "'")
    if (
        not text.isascii()
        or len(text) > 155
        or not text.startswith(
            ("SAUNA ON ", "SAUNA OFF ", "SAUNA HEATING ", "SAUNA READY ", "SAUNA TEST ")
        )
    ):
        raise cloud.Problem("Invalid SaunaBar message.")
    return text


def send(phone, text):
    keys = load()
    if not re.fullmatch(PHONE, phone) or phone == keys[2]:
        raise cloud.Problem("Check the destination phone.")
    msg = call(keys, "Messages.json", {"From": keys[2], "To": phone, "Body": prepare(text)})
    sid = msg.get("sid", "")
    state = msg.get("status")
    if not re.fullmatch(r"(SM|MM)[0-9a-fA-F]{32}", sid) or state not in STATES:
        raise cloud.Problem("Cannot verify SMS submission.")
    for delay in (2, 4, 6):
        if state in ("delivered", "failed", "undelivered", "canceled"):
            break
        time.sleep(delay)
        try:
            receipt = call(keys, "Messages/" + sid + ".json")
            if receipt.get("sid") == sid and receipt.get("status") in STATES:
                state = receipt["status"]
        except cloud.Problem:
            break
    return state
