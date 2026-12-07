#!/usr/bin/env python3
"""
Home power/heating watchdog.

Checks from the cloud (so it keeps working when the house has no power):
  1. Viessmann Vitoconnect gateway  -> via Viessmann API (PyViCare)
  2. Roborock S5 (Mi Home)          -> via Xiaomi cloud (micloud), optional

Sends a push to your phone through ntfy.sh when something stays offline
for N consecutive checks, and again when it recovers.

Env vars (set as GitHub Actions secrets):
  VICARE_EMAIL, VICARE_PASSWORD, VICARE_CLIENT_ID   required
  NTFY_TOPIC                                         required (long random string)
  XIAOMI_USERNAME, XIAOMI_PASSWORD                   optional (enables vacuum check)
  XIAOMI_COUNTRY                                     optional, default "de" (Europe)
  XIAOMI_DEVICE_NAME                                 optional, substring of the vacuum's name in Mi Home
  FAILS_BEFORE_ALERT                                 optional, default 2
  STATE_DIR                                          optional, default ./state
  DRY_RUN=1                                          print notifications instead of sending
"""

import json
import os
import sys
import time
import traceback
from pathlib import Path

import requests

STATE_DIR = Path(os.environ.get("STATE_DIR", "state"))
STATE_FILE = STATE_DIR / "state.json"
VICARE_TOKEN_FILE = STATE_DIR / "vicare_token.save"
FAILS_BEFORE_ALERT = int(os.environ.get("FAILS_BEFORE_ALERT", "2"))
DRY_RUN = os.environ.get("DRY_RUN") == "1"

ONLINE, OFFLINE, UNKNOWN = "online", "offline", "unknown"


# --------------------------------------------------------------------------- checks

def check_vicare() -> str:
    """Return ONLINE / OFFLINE / UNKNOWN for the Viessmann gateway(s)."""
    try:
        from PyViCare.PyViCareOAuthManager import ViCareOAuthManager

        oauth = ViCareOAuthManager(
            os.environ["VICARE_EMAIL"],
            os.environ["VICARE_PASSWORD"],
            os.environ["VICARE_CLIENT_ID"],
            str(VICARE_TOKEN_FILE),
        )
        data = oauth.get("/equipment/installations?includeGateways=true")
        installations = data.get("data", [])
        if not installations:
            print(f"[vicare] unexpected response: {json.dumps(data)[:500]}")
            return UNKNOWN

        any_online = False
        for inst in installations:
            for gw in inst.get("gateways", []):
                gw_status = str(gw.get("aggregatedStatus", ""))
                dev_statuses = [str(d.get("status", "")) for d in gw.get("devices", [])]
                print(f"[vicare] gateway {gw.get('serial')} ({gw.get('gatewayType')}): "
                      f"aggregatedStatus={gw_status!r} devices={dev_statuses} "
                      f"lastStatusChangedAt={gw.get('lastStatusChangedAt')}")
                if gw_status.lower() == "worksproperly" or any(s.lower() == "online" for s in dev_statuses):
                    any_online = True
        return ONLINE if any_online else OFFLINE
    except Exception:
        print("[vicare] check failed:")
        traceback.print_exc()
        return UNKNOWN


XIAOMI_BACKOFF_HOURS = 24


def check_roborock(state: dict) -> str:
    """Return ONLINE / OFFLINE / UNKNOWN for the vacuum. UNKNOWN if not configured."""
    user = os.environ.get("XIAOMI_USERNAME")
    pwd = os.environ.get("XIAOMI_PASSWORD")
    if not user or not pwd:
        return UNKNOWN
    paused_until = state.get("xiaomi_paused_until", 0)
    if time.time() < paused_until:
        left = (paused_until - time.time()) / 3600
        print(f"[roborock] skipped: Xiaomi login paused for another {left:.1f} h after a refusal")
        return UNKNOWN
    try:
        from micloud import MiCloud

        mc = MiCloud(user, pwd)
        if not mc.login():
            print("[roborock] Xiaomi login failed (wrong password, or Xiaomi wants a "
                  "security verification for this login location)")
            return UNKNOWN
        state.pop("xiaomi_paused_until", None)  # login worked, clear any pause
        devices = mc.get_devices(country=os.environ.get("XIAOMI_COUNTRY", "de")) or []
        name_filter = os.environ.get("XIAOMI_DEVICE_NAME", "").lower()
        vacuums = [
            d for d in devices
            if "vacuum" in str(d.get("model", "")).lower()
            and (not name_filter or name_filter in str(d.get("name", "")).lower())
        ]
        if not vacuums:
            models = [(d.get("name"), d.get("model")) for d in devices]
            print(f"[roborock] no vacuum found. Devices on account: {models}")
            return UNKNOWN
        for v in vacuums:
            print(f"[roborock] {v.get('name')} ({v.get('model')}): isOnline={v.get('isOnline')}")
        return ONLINE if any(v.get("isOnline") for v in vacuums) else OFFLINE
    except Exception as e:
        if type(e).__name__ == "MiCloudAccessDenied":
            print("[roborock] Xiaomi refused the login: wrong username/password, or Xiaomi "
                  "wants a security verification for logins from this location.")
            xiaomi_login_diagnostics(user, pwd)
            state["xiaomi_paused_until"] = time.time() + XIAOMI_BACKOFF_HOURS * 3600
            print(f"[roborock] pausing Xiaomi logins for {XIAOMI_BACKOFF_HOURS} h to let the block clear")
        else:
            print("[roborock] check failed:")
            traceback.print_exc()
        return UNKNOWN


def xiaomi_login_diagnostics(user: str, pwd: str) -> None:
    """Repeat the password step and print ONLY Xiaomi's reason code (logs are public)."""
    try:
        import hashlib
        from micloud import MiCloud

        mc = MiCloud(user, pwd)
        mc._init_session()
        sign = mc._login_step1()
        data = {
            "sid": "xiaomiio", "hash": hashlib.md5(pwd.encode()).hexdigest().upper(),
            "callback": "https://sts.api.io.mi.com/sts", "qs": "%3Fsid%3Dxiaomiio%26_json%3Dtrue",
            "user": user, "_json": "true",
        }
        if sign:
            data["_sign"] = sign
        r = mc.session.post("https://account.xiaomi.com/pass/serviceLoginAuth2", data=data)
        j = json.loads(r.text.replace("&&&START&&&", ""))
        print(f"[roborock] diag: result={j.get('result')!r} code={j.get('code')!r} "
              f"desc={j.get('desc')!r} needs_verification={bool(j.get('notificationUrl'))} "
              f"captcha={bool(j.get('captchaUrl'))} securityStatus={j.get('securityStatus')!r}")
    except Exception as e:
        print(f"[roborock] diag failed: {type(e).__name__}: {e}")


# --------------------------------------------------------------------------- state + notify

def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2))


def notify(title: str, message: str, priority: str = "default", tags: str = "") -> None:
    print(f"[notify] {title} | {message}")
    if DRY_RUN:
        return
    # JSON publishing: HTTP headers can't carry emoji, the JSON body can.
    prio = {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5}.get(priority, 3)
    r = requests.post(
        "https://ntfy.sh/",
        json={
            "topic": os.environ["NTFY_TOPIC"],
            "title": title,
            "message": message,
            "priority": prio,
            "tags": [t for t in tags.split(",") if t],
        },
        timeout=20,
    )
    r.raise_for_status()


def bump(state: dict, key: str, status: str) -> int:
    """Track consecutive OFFLINE results; UNKNOWN neither increments nor resets."""
    counts = state.setdefault("offline_streak", {})
    if status == OFFLINE:
        counts[key] = counts.get(key, 0) + 1
    elif status == ONLINE:
        counts[key] = 0
    return counts.get(key, 0)


# --------------------------------------------------------------------------- main

def main() -> int:
    STATE_DIR.mkdir(parents=True, exist_ok=True)  # first run: no cached state dir yet
    state = load_state()
    heating = check_vicare()
    vacuum = check_roborock(state)
    print(f"[result] heating={heating} vacuum={vacuum}")

    heat_streak = bump(state, "heating", heating)
    bump(state, "vacuum", vacuum)
    alerted = state.get("alerted")  # None or a short reason string

    # Track repeated check errors so a silently broken monitor doesn't look like "all fine".
    if heating == UNKNOWN:
        state["unknown_streak"] = state.get("unknown_streak", 0) + 1
        if state["unknown_streak"] == 4:
            notify("Home monitor can't check the heating",
                   "The Viessmann API check has failed 4 times in a row. "
                   "Look at the GitHub Actions log (login, API limits, or Viessmann outage).",
                   priority="low", tags="warning")
    else:
        state["unknown_streak"] = 0

    if heating == OFFLINE and heat_streak >= FAILS_BEFORE_ALERT and not alerted:
        if vacuum == OFFLINE:
            notify("⚡ Power or internet down at home",
                   "Heating gateway AND vacuum are both offline. Likely the main switch / "
                   "grid or the router. Send someone to check the fridge and heating.",
                   priority="urgent", tags="zap,rotating_light")
            state["alerted"] = "power"
        elif vacuum == ONLINE:
            notify("🔥 Heating offline, power looks OK",
                   "The heating gateway is offline but the vacuum is online, so the house has power "
                   "and internet. Probably a boiler/Vitoconnect problem, not a power cut.",
                   priority="high", tags="fire")
            state["alerted"] = "heating"
        else:
            notify("⚠️ Heating offline at home",
                   "The heating gateway has been offline for several checks. Vacuum status unknown, "
                   "so it could be a power cut, internet outage or heating problem.",
                   priority="urgent", tags="warning,rotating_light")
            state["alerted"] = "heating-unknown"

    elif heating == ONLINE and alerted:
        notify("✅ Home back online",
               "The heating gateway is reachable again, so power and internet are back. "
               "Fridge and heating should be running; check the ViCare app to confirm.",
               priority="default", tags="white_check_mark")
        state["alerted"] = None

    state["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
    state["last"] = {"heating": heating, "vacuum": vacuum}
    save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
