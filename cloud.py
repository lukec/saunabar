"""Nootka API client. See also John Vert's protocol notes.
https://github.com/jvert/nootka-home-assistant/blob/main/docs/protocol.md
"""

import base64
import fcntl
import http.client
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import getproxies, proxy_bypass

HOST = "controller.nootkasaunas.com"
BASE = "/prod"
SERVICE = "local.saunabar.v1"
KEY = ["-s", SERVICE, "-a", "session"]


class Problem(Exception):
    """Message suitable for the terminal or the agent. No raw error bodies."""


class Expired(Problem):
    pass


def request(route, token=None, body=None, query=None):
    if route not in (
        "/auth/login",
        "/auth/token",
        "/auth/password/recover",
        "/auth/password/reset",
        "/saunas/list",
        "/saunas/state",
        "/sessions/start",
        "/sessions/stop",
    ):
        raise Problem("Unsupported request.")
    # Fixed host, system TLS verification, no redirects or HTTP retries.
    path = BASE + route + ("?" + urlencode(query) if query else "")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "SaunaBar/1.0",
    }
    if token:
        headers["Authorization"] = "JWT " + token
    data = None if body is None else json.dumps(body).encode()
    # Honour a configured HTTP CONNECT proxy while keeping TLS end-to-end.
    proxy = urlsplit(getproxies().get("https", ""))
    if proxy.scheme == "http" and proxy.hostname and not proxy_bypass(HOST):
        conn = http.client.HTTPSConnection(proxy.hostname, proxy.port or 80, timeout=18)
        conn.set_tunnel(HOST, 443)
    else:
        conn = http.client.HTTPSConnection(HOST, timeout=18)
    try:
        conn.request("GET" if data is None else "POST", path, data, headers)
        response = conn.getresponse()
        code = response.status
        raw = response.read(1048577)
        if code in (401, 403):
            raise Expired(f"{route} returned HTTP {code}. Check account access or run login again.")
        if not 200 <= code < 300:
            if route == "/auth/login" and code == 404:
                missing = (
                    b"user does not exist",
                    b"user not found",
                    b"account not found",
                    b"no user",
                    b"email not found",
                )
                if any(word in raw.lower() for word in missing):
                    raise Problem(
                        "Nootka did not accept the login. Check the account and password."
                    )
                raise Problem(
                    "Login returned HTTP 404. Check the app account and the current API route."
                )
            raise Problem(f"{route} returned HTTP {code}.")
    except (OSError, http.client.HTTPException, ValueError):
        raise Problem(f"Could not complete {route}. Check the network and TLS settings.") from None
    finally:
        conn.close()
    if (route.startswith("/sessions/") or route == "/auth/password/recover") and (
        not raw.strip() or code != 200
    ):
        return {}
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise Problem(f"Unexpected response format from {route}.") from None
    if isinstance(value, dict) and (value.get("error") or value.get("success") is False):
        raise Problem(f"Service reported a failure on {route}.")
    return value


def extract_tokens(payload, previous=None):
    if not isinstance(payload, dict):
        raise Problem("Unexpected login response.")
    user = payload.get("user")
    sources = [user, payload] if isinstance(user, dict) else [payload]

    def find(*keys):
        return next(
            (s[k] for s in sources for k in keys if isinstance(s.get(k), str) and s[k]), None
        )

    access = find("access_token", "accessToken")
    refresh = find("refresh_token", "refreshToken") or previous
    if not access or not access.isascii() or not access.isprintable():
        raise Problem("No usable access token returned.")
    return {"access": access, "refresh": refresh}


def security(*args, stdin=b""):
    if sys.platform != "darwin":
        raise Problem("Saved login requires macOS.")
    try:
        result = subprocess.run(
            ["/usr/bin/security", *args], input=stdin, capture_output=True, timeout=45, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Problem("Keychain unavailable or timed out.") from None
    if result.returncode:
        raise Problem("Keychain item unavailable. Unlock the login keychain or run 'login'.")
    return result.stdout.strip()


def load():
    encoded = security("find-generic-password", *KEY, "-w")
    try:
        pair = json.loads(base64.b64decode(encoded, validate=True))
        if all(isinstance(pair[k], str) and pair[k] for k in ("access", "refresh")):
            return pair
    except (ValueError, KeyError, TypeError):
        pass
    raise Problem("Invalid Keychain item. Run 'login' again.")


def save(pair):
    if not pair["refresh"]:
        raise Problem("The server didn't provide a refresh token.")
    # Feed security on stdin. The base64 alphabet contains no command delimiters.
    encoded = base64.b64encode(json.dumps(pair, separators=(",", ":")).encode())
    line = ("add-generic-password -U " + " ".join(KEY) + " -w ").encode() + encoded + b"\n"
    if len(line) >= 4095:
        raise Problem("Session exceeds the Keychain CLI input limit.")
    security("-i", stdin=line)
    if load() != pair:
        raise Problem("Keychain write could not be verified.")


ROOT = Path.home() / "Library/Application Support/SaunaBar"


@contextmanager
def locked(name):
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (ROOT / (name + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def owner(access):
    data = request("/saunas/list", access)
    if isinstance(data, dict):
        data = data.get("data", data)
    devices = data.get("saunas") if isinstance(data, dict) else data
    if not isinstance(devices, list):
        raise Problem("Could not read the sauna list.")
    owners = [d for d in devices if isinstance(d, dict) and d.get("role") == "owner"]
    if len(owners) != 1 or type(owners[0].get("id")) not in (int, str) or not owners[0]["id"]:
        raise Problem("A single owned sauna is required. No sauna selected.")
    return owners[0]["id"]


def sign_in(password, email, *, reset_code=None):
    if not password or not email:
        raise Problem("Enter the account password.")
    with locked("session"):
        body = {"email": email, "password": password}
        if reset_code is None:
            reply = request("/auth/login", body=body)
        else:
            if not (reset_code.isascii() and reset_code.isdigit() and len(reset_code) == 6):
                raise Problem("Enter the six digits from the Nootka email.")
            reply = request("/auth/password/reset", body=dict(body, code=reset_code))
        pair = extract_tokens(reply)
        pair["device"] = owner(pair["access"])
        state = request("/saunas/state", pair["access"], query={"saunaId": pair["device"]})
        if not isinstance(state, dict) or "current_temperature_c" not in state.get("data", state):
            raise Problem("The controller did not return a temperature.")
        save(pair)
    return True


def session():
    with locked("session"):
        pair = load()
        if not pair.get("device"):
            raise Problem("Sign in to SaunaBar.")
        return pair


def state():
    pair = session()
    try:
        result = request("/saunas/state", pair["access"], query={"saunaId": pair["device"]})
    except Expired:
        with locked("session"):
            saved = load()
            if saved["access"] == pair["access"]:
                previous = saved["refresh"]
                new = extract_tokens(
                    request("/auth/token", body={"refreshToken": previous}), previous
                )
                new["device"] = saved["device"]
                save(new)
                saved = new
            pair = saved
        result = request("/saunas/state", pair["access"], query={"saunaId": pair["device"]})
    return pair, result.get("data", result) if isinstance(result, dict) else None


def command(pair, action, target=None, minutes=None, *, before_start=None):
    device = pair["device"]
    try:
        owned = owner(pair["access"])
    except Expired:
        if action != "stop":
            raise
        # Refresh only during the read-only preflight. Never replay a POST.
        pair, _ = state()
        owned = owner(pair["access"])
    if owned != device or pair["device"] != device:
        raise Problem("The owner account changed. Sign in again.")
    payload = {"saunaId": pair["device"]}
    if action == "start":
        if (
            type(target) is not int
            or not 30 <= target <= 90
            or type(minutes) is not int
            or not 15 <= minutes <= 60
        ):
            raise Problem("Choose 30–90 °C and 15–60 minutes.")
        payload.update(temperature=target, timer=minutes, delay=0)
        if before_start is not None:
            before_start()
    elif action != "stop":
        raise Problem("Unsupported control.")
    request("/sessions/" + action, pair["access"], body=payload)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        if sys.argv[1:] not in (["sign-in"], ["send-code"], ["reset"]) or sys.stdin.isatty():
            raise Problem("Use the SaunaBar sign-in window.")
        values = json.loads(sys.stdin.buffer.read(16384))
        email = values.get("email", "").strip()
        if not email:
            raise Problem("Enter your Nootka account email.")
        if sys.argv[1] == "send-code":
            request("/auth/password/recover", query={"email": email})
            print("Check your email for a Nootka code.")
        else:
            sign_in(
                values["password"],
                email,
                reset_code=values["code"].strip() if sys.argv[1] == "reset" else None,
            )
            print("Connected to your sauna.")
    except Problem as error:
        print(str(error))
        sys.exit(1)
    except Exception:  # noqa: BLE001 - suppress all raw sign-in diagnostics
        print("Could not connect. Please check the account and try again.")
        sys.exit(1)
