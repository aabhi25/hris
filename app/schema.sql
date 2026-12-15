-- KJS HRMS database schema (SQLite)
-- Months are stored as ISO text 'YYYY-MM-01'; dates as 'YYYY-MM-DD'.

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Company details and other single-value settings (key/value).
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- Statutory rates and payroll parameters. Each row applies from
-- effective_from until the next row, so old months keep old rates.
CREATE TABLE IF NOT EXISTS statutory_rates (
    id              INTEGER PRIMARY KEY,
    effective_from  TEXT NOT NULL UNIQUE,
    epf_rate        REAL NOT NULL,   -- employee PF, e.g. 0.12
    pf_cap          REAL NOT NULL,   -- PF wage cap for deduction, 0 = no cap
    eps_rate        REAL NOT NULL,   -- 0.0833
    edli_rate       REAL NOT NULL,   -- 0.005
    esi_ee_rate     REAL NOT NULL,   -- 0.0075
    esi_er_rate     REAL NOT NULL,   -- 0.0325
    pf_ceiling      REAL NOT NULL,   -- ECR EPF / EDLI wage ceiling
    eps_ceiling     REAL NOT NULL,
    esi_ceiling     REAL NOT NULL,
    basis_days      REAL NOT NULL,   -- monthly rate / basis days
    ot_multiple     REAL NOT NULL,   -- OT rate x normal hourly rate
    ot_divisor      REAL NOT NULL,   -- paid OT hours = actual / divisor
    ot_step         REAL NOT NULL,   -- round paid hours up to this step
    credit_p        REAL NOT NULL,
    credit_hl       REAL NOT NULL,
    credit_hf       REAL NOT NULL,
    credit_od       REAL NOT NULL,
    credit_pl       REAL NOT NULL,
    default_gst     REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS lookups (
    id       INTEGER PRIMARY KEY,
    kind     TEXT NOT NULL,          -- 'designation' | 'department'
    name     TEXT NOT NULL,
    sort     INTEGER NOT NULL DEFAULT 0,
    UNIQUE (kind, name)
);

CREATE TABLE IF NOT EXISTS clients (
    id                  INTEGER PRIMARY KEY,
    code                TEXT NOT NULL UNIQUE,     -- e.g. KJS/01
    name                TEXT NOT NULL UNIQUE,
    location            TEXT,
    gstin               TEXT,
    principal_employer  TEXT,                     -- name & address for registers
    payment_terms_days  INTEGER DEFAULT 30,
    service_description TEXT DEFAULT 'Manpower',
    gst_rate            REAL,
    epf_bill_rate       REAL DEFAULT 0.13,
    esic_bill_rate      REAL DEFAULT 0.0325,
    service_charge      REAL DEFAULT 0,           -- Rs per person per month
    bill_to_name        TEXT,
    bill_to_line1       TEXT,
    bill_to_line2       TEXT,
    bill_to_line3       TEXT,
    state_code          INTEGER,
    default_po          TEXT,
    report_contractor   TEXT,
    report_company_name TEXT,
    active              INTEGER NOT NULL DEFAULT 1,
    sort                INTEGER NOT NULL DEFAULT 0,
    internal            INTEGER NOT NULL DEFAULT 0   -- 1 = KJS's own staff: payroll only, never billed, not a client
);

CREATE TABLE IF NOT EXISTS workers (
    id                INTEGER PRIMARY KEY,
    emp_id            TEXT UNIQUE,   -- our own ID, generated automatically (e.g. KJS00001)
    code              TEXT UNIQUE,   -- the client's employee code, if the client gives one
    name              TEXT NOT NULL,
    father_name       TEXT,
    relation          TEXT DEFAULT 'F',  -- F = father, H = husband (EPFO)
    gender            TEXT,
    dob               TEXT,
    doj               TEXT,
    designation       TEXT,
    client_id         INTEGER REFERENCES clients(id),
    department        TEXT,
    client_dept_name  TEXT,          -- department as printed by the client
    client_name_alias TEXT,          -- name as printed by the client
    pf_applicable     INTEGER NOT NULL DEFAULT 1,
    esi_applicable    INTEGER NOT NULL DEFAULT 1,
    uan               TEXT,
    esic_ip           TEXT,
    bank_account      TEXT,
    ifsc              TEXT,
    pan               TEXT,
    aadhaar           TEXT,
    mobile            TEXT,
    permanent_address TEXT,
    local_address     TEXT,
    identification_marks TEXT,
    marital_status    TEXT DEFAULT 'U',  -- U unmarried, M married, W widowed, D divorced (EPFO)
    qualification     TEXT,
    blood_group       TEXT,
    emergency_contact TEXT,          -- name and phone, printed on the ID card
    email             TEXT,
    epf_registered_on TEXT,          -- date the EPFO registration file was uploaded
    pf_member_id      TEXT,          -- PF account number (Member ID) from EPFO
    esic_registered_on TEXT,
    register_sr       INTEGER,       -- Sr. no. in Form XVII / register
    dol               TEXT,          -- date of leaving
    leaving_reason    TEXT,
    exit_reason_code  TEXT,          -- EPFO exit reason (C = cessation / resigned, S, R, D, P)
    epf_exit_uploaded_on TEXT,       -- date the EPFO bulk exit file with this worker was uploaded
    notes             TEXT,
    created_at        TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at        TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS worker_documents (
    id          INTEGER PRIMARY KEY,
    worker_id   INTEGER NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
    doc_type    TEXT NOT NULL,       -- aadhaar_front, aadhaar_back, pan, marksheet, photo, passbook, other
    filename    TEXT,                -- stored file name under data/documents
    original_name TEXT,
    received    INTEGER NOT NULL DEFAULT 1,
    uploaded_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS wage_rates (
    id             INTEGER PRIMARY KEY,
    worker_id      INTEGER NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
    effective_from TEXT NOT NULL,
    basic          REAL NOT NULL,
    vda            REAL NOT NULL DEFAULT 0,
    remarks        TEXT,
    UNIQUE (worker_id, effective_from)
);

-- One row per worker per month, as read from the client's attendance report.
CREATE TABLE IF NOT EXISTS attendance (
    id             INTEGER PRIMARY KEY,
    worker_id      INTEGER NOT NULL REFERENCES workers(id),
    month          TEXT NOT NULL,
    client_id      INTEGER REFERENCES clients(id),   -- client at the time
    department     TEXT,
    days           TEXT NOT NULL DEFAULT '[]',       -- JSON list of day codes
    client_present REAL,                             -- client's "Present" total, if given
    import_id      INTEGER REFERENCES imports(id),
    UNIQUE (worker_id, month)
);

CREATE TABLE IF NOT EXISTS overtime (
    id           INTEGER PRIMARY KEY,
    worker_id    INTEGER NOT NULL REFERENCES workers(id),
    month        TEXT NOT NULL,
    actual_hours REAL NOT NULL,
    import_id    INTEGER REFERENCES imports(id),
    UNIQUE (worker_id, month)
);

-- Advances, recoveries, bus deduction, fines, damage, other deductions.
CREATE TABLE IF NOT EXISTS ledger (
    id               INTEGER PRIMARY KEY,
    worker_id        INTEGER NOT NULL REFERENCES workers(id),
    entry_date       TEXT,
    wage_month       TEXT NOT NULL,
    entry_type       TEXT NOT NULL,   -- see app.payroll.LEDGER_TYPES
    amount           REAL NOT NULL,
    particulars      TEXT,
    show_cause       TEXT,
    explanation_date TEXT,
    approved_by      TEXT,
    import_id        INTEGER REFERENCES imports(id),
    created_at       TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS imports (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL,        -- attendance | overtime | ledger | workbook
    source_name TEXT,
    summary     TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    created_by  TEXT
);

-- A locked payroll month for a client. The calculated rows are frozen
-- in `snapshot` (JSON) so later edits to rates or settings cannot change them.
CREATE TABLE IF NOT EXISTS payroll_locks (
    id         INTEGER PRIMARY KEY,
    client_id  INTEGER NOT NULL REFERENCES clients(id),
    month      TEXT NOT NULL,
    locked_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    locked_by  TEXT,
    snapshot   TEXT NOT NULL,
    UNIQUE (client_id, month)
);

CREATE TABLE IF NOT EXISTS invoices (
    id              INTEGER PRIMARY KEY,
    client_id       INTEGER NOT NULL REFERENCES clients(id),
    month           TEXT NOT NULL,
    invoice_no      TEXT,
    invoice_date    TEXT,
    po_no           TEXT,
    po_date         TEXT,
    tds             REAL DEFAULT 0,
    payment_date    TEXT,
    amount_received REAL DEFAULT 0,
    status          TEXT DEFAULT 'Draft',
    UNIQUE (client_id, month)
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    full_name     TEXT,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'operator',   -- admin | operator | viewer
    active        INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY,
    ts        TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    username  TEXT,
    entity    TEXT NOT NULL,
    entity_id TEXT,
    action    TEXT NOT NULL,
    details   TEXT
);

-- Latest "Active Members" list downloaded from the EPFO employer portal.
CREATE TABLE IF NOT EXISTS epfo_members (
    uan              TEXT PRIMARY KEY,
    member_id        TEXT,
    name             TEXT,
    gender           TEXT,
    dob              TEXT,
    doj              TEXT,
    father_name      TEXT,
    relation         TEXT,
    marital_status   TEXT,
    mobile           TEXT,
    email            TEXT,
    aadhaar_last4    TEXT,
    pan              TEXT,
    bank             TEXT,
    nomination_filed TEXT,
    aadhaar_verified TEXT,
    face_auth        TEXT,
    imported_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_att_month   ON attendance(month);
CREATE INDEX IF NOT EXISTS ix_ot_month    ON overtime(month);
CREATE INDEX IF NOT EXISTS ix_ledger_wk   ON ledger(worker_id, wage_month);
CREATE INDEX IF NOT EXISTS ix_rates_wk    ON wage_rates(worker_id, effective_from);
CREATE INDEX IF NOT EXISTS ix_audit_ent   ON audit_log(entity, entity_id);

-- Worker self-service sign-in (/my). No row, or no password_hash: the worker still has the
-- starting password (their code) and must confirm their Aadhaar's last 4 digits to set their own.
CREATE TABLE IF NOT EXISTS worker_logins (
    worker_id     INTEGER PRIMARY KEY REFERENCES workers(id) ON DELETE CASCADE,
    password_hash TEXT,
    activated_at  TEXT,
    last_login    TEXT,
    disabled      INTEGER NOT NULL DEFAULT 0
);

-- "Something wrong? Tell us": corrections a worker asks the office to make.
CREATE TABLE IF NOT EXISTS worker_requests (
    id          INTEGER PRIMARY KEY,
    worker_id   INTEGER NOT NULL REFERENCES workers(id) ON DELETE CASCADE,
    topic       TEXT NOT NULL,
    message     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open',     -- open | done
    created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    resolved_at TEXT,
    resolved_by TEXT
);

-- Bills made by hand (not from payroll): one-off services, fees, supplies. Numbered in the same
-- series as the payroll invoices.
CREATE TABLE IF NOT EXISTS other_bills (
    id                 INTEGER PRIMARY KEY,
    client_id          INTEGER REFERENCES clients(id),   -- optional: the bill-to details are copied below
    bill_to_name       TEXT NOT NULL,
    bill_to_address    TEXT,
    bill_to_gstin      TEXT,
    bill_to_state_code TEXT,
    invoice_no         TEXT,
    invoice_date       TEXT,
    po_no              TEXT,
    po_date            TEXT,
    gst_rate           REAL NOT NULL DEFAULT 0.18,
    notes              TEXT,
    tds                REAL DEFAULT 0,
    payment_date       TEXT,
    amount_received    REAL DEFAULT 0,
    status             TEXT NOT NULL DEFAULT 'Draft',
    created_at         TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    created_by         TEXT
);

CREATE TABLE IF NOT EXISTS other_bill_lines (
    id          INTEGER PRIMARY KEY,
    bill_id     INTEGER NOT NULL REFERENCES other_bills(id) ON DELETE CASCADE,
    sort        INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL,
    sac         TEXT,
    qty         REAL,
    unit        TEXT,
    rate        REAL,
    amount      REAL NOT NULL
);

-- Bonus (Payment of Bonus Act): one register per financial year and group (e.g. a client's department).
CREATE TABLE IF NOT EXISTS bonus_registers (
    id            INTEGER PRIMARY KEY,
    fy            INTEGER NOT NULL,              -- start year of the accounting year (2025 = 2025-26)
    name          TEXT NOT NULL,                 -- e.g. ASS, Site B
    client_id     INTEGER REFERENCES clients(id),
    bonus_rate    REAL NOT NULL DEFAULT 0.0833,
    min_days      REAL NOT NULL DEFAULT 30,      -- fewer days worked in the year: not eligible
    notes         TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    created_by    TEXT,
    UNIQUE (fy, name)
);

CREATE TABLE IF NOT EXISTS bonus_rows (
    id            INTEGER PRIMARY KEY,
    register_id   INTEGER NOT NULL REFERENCES bonus_registers(id) ON DELETE CASCADE,
    sr            INTEGER,
    worker_id     INTEGER REFERENCES workers(id) ON DELETE SET NULL,
    code          TEXT,
    name          TEXT NOT NULL,
    father_name   TEXT,
    designation   TEXT,
    department    TEXT,
    rate          REAL NOT NULL DEFAULT 0,       -- monthly rate the bonus wages are worked out on
    days          TEXT NOT NULL DEFAULT '[]',    -- JSON: 12 numbers, April to March
    eligible      TEXT,                          -- NULL = by days worked; 'yes' / 'no' = set by hand
    bank_account  TEXT,                          -- NULL = the worker's own bank details
    ifsc          TEXT,
    note          TEXT
);

-- A bank advice: the workers sent to the bank in one file. Open until marked paid (or cancelled).
CREATE TABLE IF NOT EXISTS bonus_advices (
    id            INTEGER PRIMARY KEY,
    register_id   INTEGER NOT NULL REFERENCES bonus_registers(id) ON DELETE CASCADE,
    pay_date      TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'Open',  -- Open, Paid, Cancelled
    debit_account TEXT,
    place         TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    created_by    TEXT,
    closed_at     TEXT,
    closed_by     TEXT
);

CREATE TABLE IF NOT EXISTS bonus_advice_rows (
    id            INTEGER PRIMARY KEY,
    advice_id     INTEGER NOT NULL REFERENCES bonus_advices(id) ON DELETE CASCADE,
    row_id        INTEGER NOT NULL REFERENCES bonus_rows(id) ON DELETE CASCADE,
    sr            INTEGER,
    name          TEXT,
    ifsc          TEXT,
    bank_account  TEXT,
    amount        REAL NOT NULL,
    outcome       TEXT                           -- NULL while open; 'paid' or 'returned'
);

CREATE TABLE IF NOT EXISTS bonus_payments (
    id            INTEGER PRIMARY KEY,
    row_id        INTEGER NOT NULL REFERENCES bonus_rows(id) ON DELETE CASCADE,
    amount        REAL NOT NULL,
    paid_on       TEXT,
    mode          TEXT NOT NULL DEFAULT 'Bank',  -- Bank, Cheque, Cash
    advice_id     INTEGER REFERENCES bonus_advices(id) ON DELETE SET NULL,
    upload_id     INTEGER REFERENCES bonus_uploads(id) ON DELETE SET NULL,  -- the bank confirmation it came from
    note          TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    created_by    TEXT
);

-- Bank confirmation uploads: the advice sheet sent back once the bank has paid. Each line is matched to a
-- worker and checked; only clean lines become payments, and only when the upload is confirmed.
CREATE TABLE IF NOT EXISTS bonus_uploads (
    id            INTEGER PRIMARY KEY,
    register_id   INTEGER NOT NULL REFERENCES bonus_registers(id) ON DELETE CASCADE,
    filename      TEXT,
    sheet         TEXT,
    sheet_date    TEXT,                          -- the date in the sheet's name, if any
    file_hash     TEXT,
    file_data     BLOB,
    status        TEXT NOT NULL DEFAULT 'Review',  -- Review, Applied, Discarded
    lines_n       INTEGER NOT NULL DEFAULT 0,
    total         REAL NOT NULL DEFAULT 0,
    paid_n        INTEGER NOT NULL DEFAULT 0,    -- lines marked paid when applied
    paid_amount   REAL NOT NULL DEFAULT 0,
    problems_n    INTEGER NOT NULL DEFAULT 0,    -- lines left out because of an error
    warnings_n    INTEGER NOT NULL DEFAULT 0,
    returned_n    INTEGER NOT NULL DEFAULT 0,    -- advice lines not in the sheet, sent back to pending
    paid_on       TEXT,
    uploaded_at   TEXT NOT NULL DEFAULT (datetime('now')),
    uploaded_by   TEXT,
    closed_at     TEXT,
    closed_by     TEXT
);

CREATE TABLE IF NOT EXISTS bonus_upload_lines (
    id            INTEGER PRIMARY KEY,
    upload_id     INTEGER NOT NULL REFERENCES bonus_uploads(id) ON DELETE CASCADE,
    sheet         TEXT,
    line_no       INTEGER,                       -- the row number in the Excel sheet
    amount        REAL,
    ifsc          TEXT,
    account       TEXT,
    name          TEXT,
    sr            TEXT,
    code          TEXT,
    row_id        INTEGER REFERENCES bonus_rows(id) ON DELETE SET NULL,
    result        TEXT,                          -- set when applied: paid, or the error that kept it out
    message       TEXT,
    payment_id    INTEGER
);

CREATE INDEX IF NOT EXISTS ix_bonus_rows   ON bonus_rows(register_id);
CREATE INDEX IF NOT EXISTS ix_bonus_upl    ON bonus_upload_lines(upload_id);
CREATE INDEX IF NOT EXISTS ix_bonus_pay    ON bonus_payments(row_id);
CREATE INDEX IF NOT EXISTS ix_bonus_advrow ON bonus_advice_rows(row_id);

-- Monthly salary payments: bank advices for a month's net pay, and what each worker has been paid.
CREATE TABLE IF NOT EXISTS salary_advices (
    id            INTEGER PRIMARY KEY,
    month         TEXT NOT NULL,                 -- the wage month, YYYY-MM-01
    client_id     INTEGER REFERENCES clients(id),
    pay_date      TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'Open',  -- Open, Paid, Cancelled
    debit_account TEXT,
    place         TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    created_by    TEXT,
    closed_at     TEXT,
    closed_by     TEXT
);

CREATE TABLE IF NOT EXISTS salary_advice_rows (
    id            INTEGER PRIMARY KEY,
    advice_id     INTEGER NOT NULL REFERENCES salary_advices(id) ON DELETE CASCADE,
    worker_id     INTEGER NOT NULL REFERENCES workers(id),
    month         TEXT NOT NULL,
    sr            INTEGER,
    code          TEXT,
    name          TEXT,
    ifsc          TEXT,
    bank_account  TEXT,
    amount        REAL NOT NULL,
    outcome       TEXT                           -- NULL while open; 'paid' or 'returned'
);

CREATE TABLE IF NOT EXISTS salary_payments (
    id            INTEGER PRIMARY KEY,
    worker_id     INTEGER NOT NULL REFERENCES workers(id),
    month         TEXT NOT NULL,
    amount        REAL NOT NULL,
    paid_on       TEXT,
    mode          TEXT NOT NULL DEFAULT 'Bank',  -- Bank, Cheque, Cash
    advice_id     INTEGER REFERENCES salary_advices(id) ON DELETE SET NULL,
    note          TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    created_by    TEXT
);

CREATE INDEX IF NOT EXISTS ix_salpay_wm  ON salary_payments(worker_id, month);
CREATE INDEX IF NOT EXISTS ix_saladv_wm  ON salary_advice_rows(worker_id, month);
CREATE INDEX IF NOT EXISTS ix_saladv_m   ON salary_advices(month);
