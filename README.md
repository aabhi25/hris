# KJS HRMS

A web-based payroll, compliance and billing system for KJS Secure Staff. It replaces the
`KJS_Payroll_FY2026-27.xlsx` workbook. It runs on an AWS Lightsail server, and everyone
uses it in a browser from any computer or phone.

**To put it on AWS, follow [DEPLOY-AWS.md](DEPLOY-AWS.md).**

## What it does

| Area | Screens |
|---|---|
| Workers | Automatic employee ID (KJS00001…), optional client code, searchable list, a profile per worker (details, wage history, pay history, attendance, advances, documents, change log), joining and leaving |
| Downloads | Workers (current tab, company and search) and Payroll (selected month) as Excel or PDF, with the columns ("heads") you tick; the choice is remembered |
| ID cards | Credit-card size (54 x 86 mm), front and back side by side, three per A4 page: photo, name, code, designation, department, site, joining date; blood group, emergency contact, mobile, UAN, ESIC IP, return address, signatory. One worker (profile) or every worker in the current list |
| Exits (Workers tab) | Workers on the previous attendance sheet but missing from the latest one, with their last working day; Mark exit (date + EPFO reason code); EPFO bulk exit file `UAN#~#DD/MM/YYYY#~#Reason` (.txt and Excel), mark as uploaded |
| EPFO active members | Import the Active Members list from the EPFO portal: PF Member IDs, nomination / Aadhaar / face-auth status, differences to copy into the app (dates of birth only when ticked), members on EPFO but not in the app and the reverse |
| PF registration (under Reports) | Workers without a UAN, the EPFO bulk registration upload file for them (.txt in the portal's `#~#` format, and Excel), mark as uploaded, enter the UANs that come back |
| Clients | Principal employers, billing terms, GST state. **KJS own staff**: payroll for KJS's own employees (attendance, payroll, wage slips, registers, PF/ESIC, salary payments, bonus) kept out of the client list and never billed; set it up once from the Clients page, then pick it in the top bar |
| Monthly work | Import the client's attendance and OT sheets (upload or paste, with a preview), advances and deductions, the payroll run with checks, month locking |
| Reports | Form XVII register of wages, muster roll, OT, advances and fines registers, workmen register, wage slips, bank advice, EPFO ECR text file, ESIC upload, employment card, service certificate. Each is available as PDF and Excel. |
| Billing | Invoice per client per month (PDF), invoice numbers, PO, TDS, payments, outstanding amounts, GST summary. **New bill**: a bill made by hand for anything outside payroll (fees, supplies, one-off services) with any number of lines, CGST + SGST or IGST from the state code, its own PDF; same invoice number series, counted in the GST summary |
| Salary payments | Each month's net pay per worker with its status: Pending, In advice, Part paid, Paid (Nothing to pay when net is 0). Bank advice in the bank's upload format for ticked workers still to be paid, only once the month is locked; paid and in-advice workers are left out so nobody is paid twice. Mark an advice paid (untick returned workers) or cancel it; cheque / cash payments on the worker; overpayments flagged |
| Bonus | Yearly bonus register per group, in the bonus sheet's layout (days for each month, G.TOTAL, wages = rate ÷ 26 × days, bonus = wages × 8.33% to 20%, eligible from 30 days). Read the bonus sheet as it is (with payments already made), or take the days from the payroll. Bank advice in the bank's format for ticked workers still to be paid. Workers are marked Paid only by uploading the bank's confirmed sheet: each line is matched by employee code or bank account, duplicates, unmatched lines, already-paid workers and amounts over the balance are listed in a review report before anything changes, and every upload is kept in the history. Each worker is Pending, In advice, Part paid or Paid, so nobody is paid twice; overpayments are flagged. Register download with the sheet's formulas |
| Admin | Company settings, dated statutory rates, users and roles, daily backups with download and restore, full change log |

The pay calculation is the workbook's calculation, unchanged. `tests/test_workbook_match.py`
checks every worker in September and October 2026, plus both invoices, against the
workbook's own figures, to the rupee.

## Every month

The Home screen lists these steps and ticks each one when it is done:

1. Add new workers, or mark leavers, on **Workers**.
2. Record wage changes on the worker's profile (**Wages and pay** tab).
3. **Attendance & OT** → *Import attendance*: upload or paste the client's sheet, check the
   preview, then save. Do the same for OT.
4. **Advances & deductions**: add entries, or paste your list.
5. **Payroll**: clear the blocking checks, then **Lock month**. A locked month is frozen.
   Only an administrator can reopen it, and must give a reason.
6. **Reports**: wage slips, Form XVII, bank advice, ECR file, ESIC file.
7. **Salary payments**: tick the workers to pay, make the bank advice, send the file to the bank,
   then mark it paid. Paid workers drop out of the list.
8. **Billing**: enter the invoice number and date, then print the invoice. Record the
   payment when it arrives.

## Users and roles

* **admin**: everything, including settings, users, reopening months and backups
* **operator**: data entry and locking
* **viewer**: look and print only

## Worker app (/my)

Workers sign in on their phone at `/my` with their code (the client's employee code, or the KJS ID).
The first password is the code itself; on first sign-in they confirm the last 4 digits of their
Aadhaar and choose their own password. They see their details (Aadhaar and bank masked), a day-by-day
attendance calendar, and wage slips for months whose payroll is **locked**, and can ask the office to
correct a detail. Admins manage this under **Admin > Worker logins** (reset password, switch off,
correction requests) and can open any worker's app read-only with **View as worker**. Workers who
have left can sign in for 90 days (Settings > Worker sign-in).

## Security

The app is on the internet, so it has these protections:

* HTTPS only. Caddy gets and renews the certificate automatically, and login cookies are
  sent only over HTTPS.
* The first administrator can only be created with a one-time setup code that is shown on
  the server.
* After 5 wrong passwords, a username is blocked for 15 minutes; after 20 wrong passwords
  from one address, that address is blocked too. Users are signed out after 60 minutes
  without activity.
* Passwords need 8+ characters and must mix letters with numbers or symbols.
* Every form carries a security code (CSRF protection), and the app sends standard browser
  security headers.
* The app runs as its own restricted user and can write only to its data folder. Ubuntu
  security updates install automatically.
* Every change is recorded in the change log, including sign-ins and failed sign-ins.

Statutory rates, ceilings and form layouts change over time. Confirm them with your CA or
labour-law consultant. The rates are on **Settings → Rates and payroll rules**, each with
the month it applies from.

## For developers

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python run.py --data ./data            # http://127.0.0.1:8765
.venv/bin/python run.py --data ./data --setup-code
.venv/bin/python run.py --data ./data --import KJS_Payroll_FY2026-27.xlsx
KJS_WORKBOOK=/path/to/workbook.xlsx .venv/bin/python -m pytest -q
```

Environment variables: `KJS_DATA_DIR` (data folder), `KJS_HTTPS=1` (behind HTTPS: secure
cookies, HSTS, trust the proxy headers), `KJS_IDLE_MINUTES` (idle sign-out, default 60).

| Path | Contents |
|---|---|
| `app/payroll.py` | The calculation engine, checks, month locks, billing amounts |
| `app/parsers.py` | Readers for the client's attendance and OT reports and for advance lists |
| `app/importer.py` | One-time import of the Excel workbook |
| `app/reports.py`, `app/output.py` | Report definitions and PDF / Excel output |
| `app/security.py` | CSRF, login throttling, idle sign-out, password rules, headers |
| `app/views/` | The screens (Flask blueprints) |
| `deploy/` | Server installer, systemd service, Caddy HTTPS config |
