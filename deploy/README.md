# Putting the demo online (Oracle Cloud free tier)

The result: a public HTTPS page where anyone can watch recorded runs, and anyone with
the **access-code link** can break the real system, watch the agent investigate, approve
the fix and see the service recover.

```
visitor ──HTTPS──► Caddy :443 ──► demo server 127.0.0.1:8000 ──► Prometheus, services, ...
                   (the only open ports: 22, 80, 443; everything else listens on 127.0.0.1)
```

Cost: $0 on Oracle's Always Free tier. Time: ~45 minutes, mostly waiting for the first
build. You need a card for Oracle's identity check (it isn't charged on Always Free).

## 1. Create the VM (Oracle Cloud console, ~10 min)

1. Sign up at cloud.oracle.com. Pick a **home region** close to you; it can't be changed
   later, and free ARM capacity differs by region.
2. **Compute > Instances > Create instance**
   - Image: **Canonical Ubuntu 24.04**
   - Shape: **Ampere > VM.Standard.A1.Flex**, **2 OCPUs, 12 GB memory** (within Always Free)
   - Boot volume: 100 GB
   - Networking: keep "assign a public IPv4 address"
   - SSH keys: "Generate a key pair" and **download the private key**
3. If it says **"Out of capacity"**: try another availability domain in the same form, or
   retry later. This is common for free ARM instances and doesn't mean anything is wrong.
4. Open the web ports in Oracle's network firewall: on the instance page, click the
   **subnet > Security Lists > Default Security List > Add Ingress Rules**:
   source `0.0.0.0/0`, TCP, destination port `80`; then the same for `443`.
   (Only 80 and 443. Never open 9090, 3001, 8090 etc.)

## 2. Install the demo (on the VM, ~30 min)

```bash
chmod 600 ~/Downloads/ssh-key-*.key
ssh -i ~/Downloads/ssh-key-*.key ubuntu@<PUBLIC_IP>

git clone https://github.com/Amoghprakash2k4/AI-OnCall-Pilot.git
cd AI-OnCall-Pilot
bash deploy/setup-vm.sh
```

The script asks for the **Gemini API key** once (hidden input) and writes `.env` with a
random **access code**. It ends by printing two links:

```
Public page (replays only):   https://1-2-3-4.sslip.io/
Link to share (live runs):    https://1-2-3-4.sslip.io/?code=Xy7...
```

`sslip.io` is a free DNS service: `1-2-3-4.sslip.io` resolves to `1.2.3.4`, so you get
HTTPS without buying a domain. To use your own domain instead, point an A record at the
VM and run `DEMO_DOMAIN=demo.example.com bash deploy/setup-vm.sh`.

## 3. Check it

- Open the public page: replays play; the "Live system" panel shows 3 green services.
- Open the code link and run **"payment-service is down"** live. After ~1-2 minutes the
  alert fires; the agent investigates (~1 minute); click **Approve**; the service
  recovers and the RCA appears (~4-5 minutes in total).

## Sharing it

- Send recruiters the **code link**. The page removes the code from the address bar
  after loading, so it doesn't show up in screenshots.
- To link to one replay: `https://<domain>/?replay=bad_deploy` (add `&skip=1` to show
  the finished result straight away).
- If the link leaks: change `DEMO_ACCESS_CODE` in `~/AI-OnCall-Pilot/.env`, then
  `sudo systemctl restart oncall-demo`. Old links then only show replays.

## Limits (all in `.env`; restart the demo after changing them)

| Setting | Default | Why |
|---|---|---|
| `DEMO_DAILY_RUNS` | 15 | Live runs per UTC day, for everyone. ~6-12 Gemini calls each, so this protects the free quota. |
| `DEMO_RUNS_PER_VISITOR` | 3 | Per visitor IP per day, so one person can't use up the day. |
| `DEMO_COOLDOWN_SECONDS` | 30 | Quiet time between runs. |
| `LLM_MIN_INTERVAL_SECONDS` | 12 | Gemini free tier: at most 5 requests a minute. |

When the daily cap is reached, the page says so and offers replays instead, so the link
never looks broken.

## Operating it

```bash
systemctl status oncall-demo            # the web server
journalctl -u oncall-demo -f            # its log (every run, every reset)
docker compose -f infra/docker-compose.yml ps
git pull && bash deploy/setup-vm.sh     # update to the latest code
```

- **After a reboot** both services start by themselves (`oncall-stack`, then `oncall-demo`).
- **If the server restarts mid-run**, it sees the firing alert at startup and undoes every
  scenario before accepting new runs.
- **Oracle reclaims idle free VMs** (CPU under ~20% for 7 days). The demo's constant load
  generator and three JVMs usually keep it above that; if the instance is ever stopped,
  start it again from the console. Converting the account to Pay As You Go (still free
  for Always Free resources) stops reclamation.

## What's exposed, and what isn't

- Open: 22 (SSH, key only), 80 (redirects to HTTPS), 443 (the demo page).
- Every docker port is bound to `127.0.0.1` (infra/docker-compose.yml), and Oracle's
  security list blocks everything else as a second layer.
- Visitors can only: read the page, watch, start one of 6 fixed scenarios (with the code),
  and approve or reject the action of the run *they* started. The remediation server still
  checks its allow-list, rate limit and single-use approval (demo/policy.yaml).
- The Gemini key stays in `.env` on the VM (mode 600). The browser never sees it.
