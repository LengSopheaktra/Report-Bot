# Telegram Video Report Bot

Auto-counts video submissions with zero typing required:

- A video sent as a **new message** → counted as **Recorded**
- A video sent as a **reply** to a raw video → counted as **Edited**, matched back to the original sender
- **No video files are stored** - only the event (who / when / recorded or edited) is saved.

## 1. Setup

```bash
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env`:

- `BOT_TOKEN` — your bot token from @BotFather
  **Important:** since your token was shared in our chat, regenerate it in
  @BotFather (`/mybots` → your bot → API Token → Revoke) before going live,
  so the old one stops working.
- `ADMIN_IDS` — your own Telegram numeric ID (send `/myid` to the bot once
  it's running, in a private chat with it, to find this)

## 2. Run it

```bash
export $(cat .env | xargs)   # loads BOT_TOKEN / ADMIN_IDS / DB_PATH
python3 bot.py
```

Add the bot to your group and give it permission to read messages.

## 3. Set up the roster

For each person, reply to one of their messages in the group with:

```
/register <Name> <Week> [Round]
```

Example:

```
/register Thorn 1 1
```

This links their Telegram account to their Name/Week/Round. Do this
once per person; update it again only when someone changes week.

## 4. Day to day

- People just post videos normally - nothing else to do.
- `/summary` — live totals for the current month, by team/week/person.
- `/export [YYYY-MM]` — generates the Excel report and sends it into the chat.
  Defaults to the current month if you don't specify one.

## 5. Keep it running always-on

**Option A — quick and simple (works anywhere with Python):**

```bash
nohup python3 bot.py > bot.log 2>&1 &
```

This keeps it running after you close the terminal. To stop it later:
`pkill -f bot.py`.

**Option B — recommended for a real server (Linux, systemd):**

Create `/etc/systemd/system/video-bot.service`:

```ini
[Unit]
Description=Telegram Video Report Bot
After=network.target

[Service]
WorkingDirectory=/path/to/telegram-video-bot
EnvironmentFile=/path/to/telegram-video-bot/.env
ExecStart=/path/to/telegram-video-bot/venv/bin/python3 bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now video-bot
sudo systemctl status video-bot     # check it's running
journalctl -u video-bot -f          # live logs
```

This restarts the bot automatically if it ever crashes or the server reboots.

## Notes / current limits (v1 - testing with Week 1)

- The Excel export is a clean table (Week, Name, Recorded, Edited) with a
  grand total — not yet the exact side-by-side visual layout of your
  original sheet. Once the counting logic is confirmed correct in testing,
  I can refine the export to match your original layout exactly.
- Unregistered senders' videos are ignored (not counted) - register everyone
  who should be tracked.
- "Round" defaults to 1; update via `/register` when a new round starts.
