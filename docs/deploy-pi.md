# Deploying on a Raspberry Pi

1. Get the code onto the Pi (clone the repo, or `rsync`/`scp` it over — exclude
   `.venv`, `.env`, `*.db`, `bc_bot.log*` and `devvit/node_modules`), then set up
   the venv on the Pi itself (a venv can't be copied between machines):

   ```
   git clone <this-repo-url> ~/BC_BOT
   cd ~/BC_BOT
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env
   ```

   The Pi only runs the bot; `devvit/` is deployed from your PC (see [devvit/README.md](../devvit/README.md)).

2. Fill in `.env` (see [Setup in the README](../README.md#setup)), then verify before wiring up the service:

   ```
   python -m bc_bot.dry_run --once
   ```

3. Install as a `systemd` service so it survives reboots. `deploy/bc-bot.service`
   assumes `User=pi` and `WorkingDirectory=/home/pi/BC_BOT` — adjust those (and
   `ExecStart`) if your username or clone path differ, then:

   ```
   sudo cp deploy/bc-bot.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now bc-bot
   ```

   Check status and logs with:

   ```
   sudo systemctl status bc-bot
   journalctl -u bc-bot -f      # live systemd/stdout logs
   tail -f ~/BC_BOT/bc_bot.log  # the bot's own rotating log file
   ```

   Updating an existing install: `git pull`, add any new `.env` keys, then
   `sudo systemctl restart bc-bot`. New DB tables are created automatically.
