# Putting KJS HRMS on AWS (Lightsail)

You end up with the payroll at `https://payroll.yourdomain.in`, or at an address based on
the server's IP if you have no domain. Every user opens it in a browser from any computer
or phone. No office PC is involved.

**Time needed:** about 30 minutes. **Cost:** a Lightsail server of about $7 a month
(1 GB memory), plus about $1 a month for automatic snapshots. The first 3 months of the
server may be free under Lightsail's offer. The Lightsail pricing page has the current
prices.

---

## 1. Create the server

1. Sign in to the AWS console and open **Lightsail** (search "Lightsail" at the top).
2. Click **Create instance**.
   - **Region:** Mumbai (ap-south-1), so the data stays in India.
   - **Platform:** Linux/Unix. **Blueprint:** *OS Only* → **Ubuntu 24.04 LTS**.
   - **Plan:** choose a plan **with a public IPv4 address** and **1 GB memory**. The
     0.5 GB plan also works (the setup adds a safety swap file) but is slower.
   - **Name:** `kjs-hrms`.
   - Click **Create instance** and wait until it shows *Running*.

## 2. Fixed address and firewall

1. Open the instance → **Networking** tab.
2. **Static IP:** click *Attach static IP*, then create and attach one. It is free while
   attached. Write the number down, for example `13.233.45.67`.
3. **IPv4 Firewall:** make sure there are rules for **HTTP (80)** and **HTTPS (443)**. Add
   HTTPS if it is missing. Keep SSH (22). To restrict SSH, edit the rule and tick
   *Restrict to IP address* → *Allow Lightsail browser SSH*.

## 3. (Optional) Point your domain at the server

If you have a domain, open its DNS settings (GoDaddy, Hostinger, Cloudflare, etc.) and add:

| Type | Name / Host | Value | TTL |
|---|---|---|---|
| A | `payroll` | your static IP, e.g. `13.233.45.67` | default |

Wait about 10 minutes, then continue. Without a domain, skip this step: the app will be at
`https://13-233-45-67.sslip.io` (your IP with dashes). You can switch to a domain later by
re-running the installer with the domain.

## 4. Copy the app to the server and install it

**4.1 Get the server's key (once).** In Lightsail open **Account → SSH keys** (top right
menu → *Account*), scroll to **Default keys** and click **Download** next to the Mumbai key.
You get a file like `LightsailDefaultKey-ap-south-1.pem`. Keep it private: it opens the
server.

**4.2 Copy the zip to the server.** Put `kjs-hrms-<version>.zip` and the key file in the
same folder on your PC, for example `Downloads`. Then either:

* **PowerShell** (built into Windows 10/11): open the folder in File Explorer, type
  `powershell` in the address bar and press Enter, then run (use your static IP and the
  zip's real name):

```powershell
scp -i LightsailDefaultKey-ap-south-1.pem kjs-hrms-1.1.zip ubuntu@13.233.45.67:~
```

  Type `yes` if it asks whether to trust the server.

* **or FileZilla** (free, drag and drop): *Edit → Settings → SFTP → Add key file* (choose
  the .pem). Then connect with Host `sftp://13.233.45.67`, Username `ubuntu`, and drag the
  zip into the right-hand pane.

**4.3 Install.** On the instance page click **Connect using SSH**. A terminal opens in the
browser. Type these lines, pressing Enter after each:

```bash
sudo apt-get install -y unzip
```

```bash
unzip -o kjs-hrms-*.zip
```

With a domain:

```bash
sudo bash kjs-hrms/deploy/install.sh payroll.yourdomain.in
```

Without a domain:

```bash
sudo bash kjs-hrms/deploy/install.sh
```

It takes 2–4 minutes. At the end it prints the address and a **setup code**. Copy both.

## 5. First sign-in

1. Open the address in a browser. If you see a certificate warning, wait one minute and
   reload: the certificate is issued automatically the first time.
2. Enter the **setup code**, then your name, a username and a strong password (8+
   characters, letters plus numbers or symbols). This is the administrator account.
3. You are taken to **Import workbook**. Upload `KJS_Payroll_FY2026-27.xlsx` to bring over
   all workers, rates, attendance, OT, advances and invoices.
4. Open **Settings** and fill in the bank details, licence number and LIN (still blank in
   the workbook).
5. Open **Users** and create an account for each person (*operator* for data entry,
   *viewer* for look-and-print only). Do not share the admin login.

## 6. Turn on automatic snapshots (do not skip)

Instance → **Snapshots** tab → **Automatic snapshots: On**. AWS then keeps a daily copy of
the whole server for the last 7 days.

The app also keeps its own daily data backups (Admin → **Backups**). **Once a week**,
download the newest data backup and the documents .zip from that page, and keep them
somewhere outside AWS.

Optional: in the AWS console, open **Billing → Budgets** and create a monthly budget of
$10 with an email alert, so a surprise bill can't happen.

---

## Updating to a new version

Copy the new zip to the server (step 4.2), then in **Connect using SSH**:

```bash
rm -rf kjs-hrms && unzip -o kjs-hrms-*.zip
```

```bash
sudo bash kjs-hrms/deploy/install.sh
```

The installer backs up the data first, keeps the data and the address, and restarts the
app. Users only need to reload the page.

## If something goes wrong

| Problem | What to do |
|---|---|
| `scp` says "UNPROTECTED PRIVATE KEY FILE" or "permission denied" | Move the .pem into your user folder (`C:\Users\<you>`) and try again, or use FileZilla instead. |
| Page does not open at all | Lightsail → Networking: check the HTTPS (443) firewall rule. Check that the domain's A record points to the static IP. |
| Certificate warning that does not go away | Same checks as above. Then `sudo systemctl restart caddy` and wait a minute. |
| "Service unavailable" / error page | `sudo systemctl restart kjs-hrms`. To see why: `sudo journalctl -u kjs-hrms -n 50` |
| Lost the setup code (before the first account exists) | `sudo -u kjs env KJS_DATA_DIR=/var/lib/kjs-hrms /opt/kjs-hrms/.venv/bin/python /opt/kjs-hrms/run.py --setup-code` |
| Forgot the admin password | Another admin can set a new one under **Users**. If there is no other admin, restore a backup, or ask whoever maintains the app. |
| Need everything back after a disaster | Create a new instance from a Lightsail snapshot, or install fresh and use **Backups → Restore from a downloaded backup**. |

## Where things are on the server

| Path | What |
|---|---|
| `/opt/kjs-hrms` | The app (replaced on each update) |
| `/var/lib/kjs-hrms/kjs-hrms.db` | All the data, in one file |
| `/var/lib/kjs-hrms/documents/` | Uploaded worker documents |
| `/var/lib/kjs-hrms/backups/` | Daily data backups |
| `/etc/kjs-hrms/domain` | The address the app is served on |
| `/etc/caddy/Caddyfile` | HTTPS setup (Caddy renews certificates automatically) |
