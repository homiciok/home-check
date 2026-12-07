# Home monitor

Checks every 15 minutes from GitHub's servers whether the Viessmann heating gateway (and, optionally, the Roborock S5 in Mi Home) is online. It pushes an alert to your phone when the house drops offline and another when it comes back.

| Heating | Vacuum  | Alert |
|---------|---------|-------|
| offline | offline | ⚡ Power or internet down at home (urgent) |
| offline | online  | 🔥 Heating offline, power looks OK |
| offline | unknown | ⚠️ Heating offline at home (urgent) |
| back online after an alert | | ✅ Home back online |

You get an alert only after 2 offline checks in a row (about 30 min), so a short Wi-Fi blip won't send anyone to the house for nothing.

## Setup (about 20 minutes)

### 1. Phone notifications (ntfy)
1. Install the **ntfy** app (Android or iOS).
2. Subscribe to a topic with a long random name, for example `home-tm-8f3k2p9xq7`. Anyone who knows the name can read the messages, so don't make it guessable.

### 2. Viessmann API client ID
1. Go to the Viessmann developer portal (https://app.developer.viessmann-climatesolutions.com) and log in with your ViCare account.
2. Create a new client:
   - Google reCAPTCHA: **disabled**
   - Redirect URI: `vicare://oauth-callback/everest`
3. Copy the **Client ID**.

The free tier allows a limited number of API calls per day. One call every 15 minutes (96 a day) is far below that limit.

### 3. GitHub repo
1. Create a **public** repo and push these files to it. On a public repo, Actions minutes are free and unlimited, and secrets stay hidden. If you use a private repo, change the cron to `*/30` so you stay inside the 2,000 free minutes a month.
2. Go to **Settings → Secrets and variables → Actions → New repository secret** and add:
   - `VICARE_EMAIL`, `VICARE_PASSWORD`, `VICARE_CLIENT_ID`
   - `NTFY_TOPIC`
   - optional: `XIAOMI_USERNAME`, `XIAOMI_PASSWORD` (your Mi Home login)
3. Optional, on the **Variables** tab: `XIAOMI_COUNTRY` (default `de` = Europe server) and `XIAOMI_DEVICE_NAME` (part of the vacuum's name in Mi Home).
4. Open the **Actions** tab, choose **Home monitor → Run workflow**, then open the log. You should see lines like:
   ```
   [vicare] gateway 7571... (VitoconnectOpto1): aggregatedStatus='WorksProperly' devices=['Online', ...]
   [roborock] Roborock S5 (roborock.vacuum.s5): isOnline=True
   [result] heating=online vacuum=online
   ```

### 4. Test it for real
Unplug the router for about 40 minutes. You should get the ⚡ alert, then ✅ after you plug it back in.

## Known catches

- **Xiaomi login from GitHub's servers.** Xiaomi sometimes asks for extra security verification (SMS or email code) when a login comes from an unfamiliar location, such as a US data centre. If that happens, the log says `Xiaomi login failed`, and the vacuum check stays "unknown". The heating alerts still work; they're just less specific. Removing the Xiaomi secrets turns the vacuum check off completely.
- **GitHub schedules aren't exact.** Runs can start 5–15 minutes late when GitHub is busy. That's fine for this use.
- **The 60-day pause.** GitHub stops scheduled workflows on repos with no activity for 60 days. The workflow's keep-alive step makes an empty commit about every 50 days to prevent this.
- **Broken monitor warning.** If the Viessmann check errors 4 times in a row (wrong password, API change), you get a low-priority "monitor can't check" message, so a silently broken monitor doesn't look like "all fine".

## Run locally (optional)
```bash
pip install -r requirements.txt
export VICARE_EMAIL=... VICARE_PASSWORD=... VICARE_CLIENT_ID=... NTFY_TOPIC=...
DRY_RUN=1 python monitor.py      # prints alerts instead of sending
```
