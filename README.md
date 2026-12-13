# TV, Stocks & Assistant Bot

A comprehensive Discord bot that combines entertainment tracking (TV shows, movies), financial monitoring (stocks + portfolio), utility features (weather), and productivity (reminders/todos/habits).

## Features

### TV & Movies
- **Subscriptions**: get DM notifications when new episodes air / movies release
- **Info lookups**: rich embeds with ratings, air dates, networks, and posters (TMDB)
- **Trending & discovery**: see popular shows/movies

### Stocks & Portfolio
- **Quotes**: track US and international tickers (e.g. `NOV.DE`, `.WA`)
- **Tracking**: track positions (qty + purchase price) and show performance
- **Alerts**: price targets above/below and other monitoring
- **Charts**: price history charts and portfolio charts
- **Earnings & dividends**: `/earnings` and `/dividends` for a symbol, `/earnings_calendar` for your tracked stocks, and opt-in DM reminders before earnings via `/earnings_alerts on [lead_days]`
- **Per-user opt-out**: stock commands are on by default; turn them off for yourself with `/stocks_disable` and back on with `/stocks_enable`

### Weather
- **Slash command**: `/weather` for current conditions + forecast
- **Scheduled DMs**: optional scheduled weather notifications (configured via `settings`)

### Power Outages (Katowice)
- **On-demand check**: `/power check [street] [house_number]` for active and upcoming planned/unplanned outages in Katowice (powered by TAURON Dystrybucja, no API key required)
- **DM alerts**: `/power subscribe [street] [house_number] [lead_minutes]` to get notified when matching outages appear, change, or are about to start (default 60-minute pre-start reminder for planned outages)
- **Manage subscriptions**: `/power list` and `/power unsubscribe [street|all]`

### Reminders & Productivity
- **Reminders**: one-off + repeating reminders (timezone-aware)
- **To-dos**: add/list/complete items with stats + graphs
- **Habits**: recurring habits with reminders, streaks, and analytics

### Books, Reading & Games
- **Author subscriptions**: get notified when an author releases a new book
- **Reading progress**: track pages / kindle / audiobook progress
- **Game info**: Steam-first lookups with Wikipedia/PCGamingWiki fallback

---

## Setup & Configuration

### Prerequisites
- Python 3.10+ (for local dev) or Docker
- Discord Bot Token
- TMDB API Key
- AlphaVantage API Key
- OpenWeatherMap API Key

### Environment Variables
Create a `.env` file inside `tv_and_stockmarket_bot/` (same folder as `bot.py`).

Tip: copy `.env.example` to `.env` and fill it in.

```env
DISCORD_BOT_TOKEN=your_discord_token
TMDB_API_KEY=your_tmdb_key
ALPHA_VANTAGE_API_KEY=your_av_key
OPENWEATHERMAP_API_KEY=your_owm_key
```

#### Standalone TMDB Secret (Optional)
If you prefer not to keep or change the TMDB secret inside `.env`, you can provide it separately using any of:
- A secret file at `secrets/tmdb_api_key.txt` or `tmdb_api_key.txt` (or `.env.tmdb`) containing just your TMDB key.
- The `TMDB_API_KEY_FILE` environment variable pointing to your secret file path (e.g. `/run/secrets/tmdb_api_key` in Docker).

When present, standalone secret files automatically take precedence.

#### Book Release Alerts

Set `HARDCOVER_API_TOKEN` in your local `.env` or as a repository Actions secret to use Hardcover for release alerts. The dedicated Actions secret takes precedence over a token in `ENV_FILE`. [Create a Hardcover token](https://hardcover.app/account/api).

The bot keeps existing author subscriptions and matches them to Hardcover by exact author name. Hardcover alerts use the catalog's work release date, cover the past 60 days, and start with releases dated after the subscription day. Each user gets one alert per Hardcover work, including coauthored books. The bot checks titles against prior Open Library alert history when moving a work to Hardcover.

Open Library provides author search and serves as the alert source when Hardcover is unconfigured or an author match is missing or ambiguous. Open Library alerts use the catalog's first-publication year and look for works first published in the current calendar year.

---

## 🚀 Local Development

### Option 1: Using Docker Compose (Recommended)
From the `tv_and_stockmarket_bot/` directory:

```bash
docker compose up -d --build
```

*Or manually with docker run / PowerShell:*
```powershell
.\docker-run-persistent.ps1
```
```bash
docker build -f bot.Dockerfile -t discord-bot:latest .
docker run -d --name bot-container \
  -v $(pwd)/data:/app/data \
  --env-file .env \
  discord-bot:latest
```

### Option 2: Direct Python
From the `tv_and_stockmarket_bot/` directory:

1. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Run the bot:**
   ```bash
   python bot.py
   ```

---

## Commands & Help

- **Prefix commands**: use `!` (example: `!help`, `!my_portfolio`)
- **Slash commands**: type `/` in Discord to browse and run commands
- **Custom help**:
  - `!help` shows categories + commands
  - `!help <command>` shows detailed help
  - `!help <category>` shows commands in a category

If you add the bot to a new server and slash commands don’t appear immediately, run `!sync` (requires Manage Server) to sync commands for that guild.

## ☁️ Deployment (Docker)

1. **Transfer files** to your server.
2. **Build the image:**
   ```bash
   docker build -f bot.Dockerfile -t discord-bot:latest .
   ```
3. **Run the container:**
   ```bash
   docker run -d --name bot-container \
     --restart unless-stopped \
     -p 5000:5000 \
     -v $(pwd)/data:/app/data \
     --env-file .env \
     discord-bot:latest
   ```

Note: port `5000` is used by the built-in Flask uptime endpoint and can be omitted if you don’t need to expose it.

## 📂 Data Persistence
The bot uses an SQLite database located at `data/app.db`.
- **Docker:** Map a host volume to `/app/data`.
- **Local:** The `data/` folder will be created automatically in your project root.

---

## Inviting the Bot
When inviting the bot to a server, make sure you include **both** scopes:
- `bot`
- `applications.commands`

The bot also needs the permissions required by the features you use (and must be able to DM users for DM notifications).

## License
MIT
