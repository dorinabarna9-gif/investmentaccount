# Running the portfolio agent on a small VPS, reachable only over Tailscale

The server has no public web port. The app listens on 127.0.0.1, and `tailscale serve` shares it over HTTPS
with devices signed in to your own tailnet (your phone and laptop). After setup, public SSH is closed too.

Cost: a Hetzner CX22 (2 vCPU, 4 GB) is about 4-5 EUR a month. Tailscale's free personal plan is enough.

## What you do (about 20 minutes)

1. **Tailscale.** Create a free account at tailscale.com and install the app on your phone and computer.
   Sign in on both.
2. **Hetzner.** In the Hetzner Cloud console: New project, then Add server.
   - Location: any EU one (Falkenstein, Nuremberg or Helsinki). Image: **Ubuntu 24.04**. Type: **CX22**.
   - SSH key: add your computer's public key (`~/.ssh/id_ed25519.pub`). Don't use a root password.
   - Firewall: create one that allows only inbound TCP 22 for now (you'll remove it in step 6).
   - Optional: enable Backups (+20%) for whole-server snapshots, on top of the app's own nightly backup.
3. **Bootstrap.** The repo is private, so copy the script up from your computer (inside your checkout):

   ```bash
   scp deploy/bootstrap.sh root@SERVER_IP:
   ```

   Then log in and run it:

   ```bash
   ssh root@SERVER_IP
   ```

   ```bash
   bash bootstrap.sh
   ```

   It will stop twice and ask you to:
   - open a Tailscale login link (adds the server to your tailnet as `portfolio`);
   - add a read-only **deploy key** it prints to GitHub: repo Settings → Deploy keys → Add, write access off.
4. **Secrets.** On the server:

   ```bash
   sudo -u agent nano /home/agent/investmentaccount/.env
   ```

   Set `APP_PASSWORD` (long, unique). `APP_SECRET` is pre-filled. Add `ANTHROPIC_API_KEY`,
   `FINNHUB_API_KEY`, `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` when you have them. Then:

   ```bash
   systemctl restart portfolio-agent
   ```

5. **Use it.** On your phone (Tailscale on), open `https://portfolio.<your-tailnet>.ts.net`, sign in and upload
   your Revolut CSV under Settings. If you use ticker renames (ANAB → TRAX), copy your `config.yaml` into
   `/home/agent/investmentaccount/` too.
6. **Close public SSH.** Check that this works from your computer, over Tailscale:

   ```bash
   ssh agent@portfolio
   ```

   Then, on the server:

   ```bash
   bash /home/agent/investmentaccount/deploy/lockdown.sh
   ```

   Then delete the TCP 22 rule from the Hetzner firewall. From now on the server is reachable only from your
   tailnet.

## What runs

| Unit | When | What |
|---|---|---|
| `portfolio-agent.service` | always, restarts on failure | `agent serve` (API + UI on 127.0.0.1) |
| `portfolio-briefing.timer` | Mon-Fri 07:40, server time zone (`TIMEZONE`, default Europe/Berlin) | `agent briefing --send` to Telegram |
| `portfolio-discovery.timer` | Sundays 19:00, server time zone | `agent discover --send`: new ideas digest to Telegram (about 8 Claude panel reviews) |
| `portfolio-backup.timer` | nightly 03:15 | `agent backup --keep 14`: database, statement, config, profile into `data/backups/` (never `.env`) |
| unattended-upgrades | daily | Ubuntu security patches |

## Everyday commands (on the server)

```bash
systemctl status portfolio-agent
```

```bash
journalctl -u portfolio-agent -n 100
```

```bash
journalctl -u portfolio-briefing -n 50
```

```bash
sudo systemctl start portfolio-briefing
```

Update to the latest code:

```bash
sudo -iu agent bash -c 'cd investmentaccount && git pull && ~/.local/bin/uv sync --frozen --no-dev' && sudo systemctl restart portfolio-agent
```

## Notes

- The app never trades and holds no brokerage credentials. What the server holds is your statement and keys,
  so keep the server off the public internet (step 6) and keep `.env` at mode 600 (bootstrap does this).
- The bootstrap clones the working branch `claude/affectionate-bohr-vhtttl`. Once it's merged to `main`,
  set `BRANCH=main` (or `git checkout main` on the server).
