# ShiftGrid

**Offline, constraint-aware staff shift planner for small teams.** Import staff, availability and shift requirements from CSV; keep a local SQLite roster; assign staff manually or let a bounded deterministic planner fill vacancies; validate and export an inspectable schedule.

This is an **AI-assisted independent portfolio project**, developed from a synthetic retail scenario, not a commissioned customer deployment or a claim about an applicant's independent programming experience. All demo names, shifts and availability are fictional.

## Features

- SQLite storage with foreign keys, indexed relationships, transactional changes, schema versioning and safe default import behavior.
- Staff may hold multiple roles. Requirements express role, shift start/end and seat count.
- Staff must be available for the entire shift; touching or overlapping availability windows are merged.
- Half-open time intervals allow an employee to work adjacent shifts without overlap.
- Weekly per-person hour limits are checked by local ISO year/week; overnight shifts crossing Monday midnight are correctly split across both weeks.
- Manual assignment/unassignment, no duplicate seats or overstaffing.
- Automatic planner with deterministic greedy seed and bounded branch-and-bound search: maximize filled slots, preserve existing assignments, report whether the best slot count is proven or the search budget was reached.
- Dry-run before persisting assignments; repeat plan is idempotent after the roster is full.
- Detect hard violations and underfilled shifts; export both assigned and unfilled seats to CSV. Cells starting with spreadsheet formula characters are escaped.
- No web connection, account, AI API, paid library, server, or runtime dependency outside Python's standard library.

## Quick start

Requires Python 3.10 or newer with the standard-library SQLite module.

```bash
python shiftgrid.py --db example.sqlite3 init
python shiftgrid.py --db example.sqlite3 load \
  --staff demo/staff.csv \
  --availability demo/availability.csv \
  --shifts demo/shifts.csv

# Preserve a manager's manual assignment:
python shiftgrid.py --db example.sqlite3 assign S01 B02

# Preview, then save the proposed assignments:
python shiftgrid.py --db example.sqlite3 plan --dry-run
python shiftgrid.py --db example.sqlite3 plan

python shiftgrid.py --db example.sqlite3 validate
python shiftgrid.py --db example.sqlite3 status
python shiftgrid.py --db example.sqlite3 export example_roster.csv
```

Expected final validation: `11/11 slots covered; 0 unfilled; 0 hard violations.` The exact exported demo is [demo/roster.csv](demo/roster.csv).

Run the entire demo in a temporary directory without leaving a database behind:

```bash
python demo/run_demo.py
```

### CLI reference

| Command | Purpose |
|---|---|
| `init` | Initialize a new database; refuses an unrelated schema. |
| `load --staff FILE --availability FILE --shifts FILE` | Validate three CSVs and import them as one transaction into an empty database. |
| `load ... --replace` | Replace all staff, shift requirements, and assignments explicitly; back up the database first. |
| `assign SHIFT_ID STAFF_ID` | Create a manual assignment if every hard constraint passes. |
| `unassign SHIFT_ID STAFF_ID` | Remove exactly one existing assignment. |
| `plan [--dry-run] [--max-nodes N]` | Fill currently unstaffed slots, preserving existing valid assignments. |
| `validate` | Report coverage and hard violations. |
| `status` | Include each assigned employee's weekly hours. |
| `export FILE.csv [--overwrite]` | Export a coherent CSV snapshot; do not replace another file unless explicitly requested. |

Pass `--db FILE` **before** the subcommand. Default is `shiftgrid.sqlite3`. Exit codes: 0 = success/full roster for plan or validation; 1 = unresolved open slots; 2 = invalid input, hard violations, or storage failure. A partial plan persists valid additions unless `--dry-run` is set. It never fills a slot using an unqualified or unavailable employee.

## Input data

All CSVs use UTF-8 (BOM accepted), exact headers, comma delimiters, and standard CSV quoting. Names can include commas when quoted. Identifiers and roles use 1–40 ASCII letters, numbers, dots, dashes and underscores (start alphanumeric; case-sensitive). Dates are local wall-clock `YYYY-MM-DDTHH:MM`, planning years 1900–2100, with end strictly after start.

**staff.csv**

```csv
staff_id,name,roles,max_weekly_hours
A01,Ari,cashier|stock,24
B02,Bela,cashier,37.5
```

Hours must resolve to whole minutes, between 1 and 10,080 minutes (168h). Roles separated by `|`. Duplicate staff IDs fail rather than overwrite. Names 1–100 characters; embedded control characters rejected.

**availability.csv**

```csv
staff_id,start,end
A01,2027-01-04T07:00,2027-01-04T17:00
B02,2027-01-04T07:00,2027-01-04T12:00
B02,2027-01-04T12:00,2027-01-04T18:00
```

Each window must refer to known staff, last no more than 31 days. Exact duplicate rows consolidate; adjacent/overlapping windows merge. No availability means no candidate assignments.

**shifts.csv**

```csv
shift_id,name,start,end,role,required
S01,Senin kasir,2027-01-04T08:00,2027-01-04T12:00,cashier,2
```

Unique shift IDs, 1–100 required seats, shift no longer than 24 hours. Roles are case-sensitive. An unmatched role is allowed as a requirement but will be shown as unfilled.

## Architecture

```text
CSV contracts -> strict parsing -> transactional SQLite
                                     |
                              coherent model
                                     |
                 +-------------------+-------------------+
                 |                                       |
           hard validation                        bounded planner
                 |                                       |
           coverage/status                 atomic valid assignments
                 +-------------------+-------------------+
                                     |
                              CSV roster export
```

Tables: `staff`, `roles` (staff role set), `availability` (time windows), `shifts` (role and required headcount), `assignments` (unique staff/shift pair). Indexes support availability and staff assignment lookups. The planner groups open slots by shift, prioritizes smaller candidate pools, greedily seeds a valid result, then enumerates candidate combinations with upper-bound pruning. Its primary objective is **number of filled seats**, not wage, preference, fairness or commercial optimization. Lower assigned minutes is a deterministic candidate-order heuristic, not an optimal fairness guarantee. A node budget limits branch-and-bound work; a completed full roster proves the maximum possible filled count without exhaustive traversal.

SQLite writes use immediate transactions; database reads for status/export use a single snapshot. This is a local single-user CLI, not a multi-tenant web service. Protect the SQLite file and exported CSV if they contain real employee details. No automatic personal-data upload is implemented. On filesystems without hard links, export in a private/local native directory, then copy the CSV to the desired location; no-overwrite mode deliberately avoids overwriting through an unsafe fallback.

## Testing

```bash
python -m unittest discover -s tests -v
```

48 tests cover malformed inputs, adjacent intervals, duplicate data, transactions, assignment rules, ISO-week transitions, greedy-trap recovery, budget cutoffs, idempotency, CSV injection protection, invalid database states, and an end-to-end subprocess test. The planner is also checked against a separate exhaustive oracle over 50 seeded random small instances. See [TESTING.md](TESTING.md).

## Batasan dan cara pakai di Android

ShiftGrid cocok sebagai alat bantu penyusunan roster, bukan pengganti persetujuan manajer atau pengecekan hukum ketenagakerjaan. Belum mencakup aturan istirahat, minimal jeda antarshift, cuti berbayar, upah/lembur, prioritas preferensi, perhitungan DST, integrasi payroll, ataupun UI grafis. Gunakan satu zona waktu lokal tanpa DST; batas 180 slot terbuka tiap eksekusi membantu menjaga pencarian tetap terbatas. Bila perlu, bagi dataset secara aman berdasarkan periode; perhatian khusus pada jam lintas minggu dan shift yang melewati batas periode. Planner mempertahankan semua penugasan yang sudah tersimpan; untuk jadwal ulang, hapus penugasan yang ingin diubah secara sadar.

Untuk Termux, Python dapat dipasang dengan `pkg install python`; ekstrak proyek di direktori home Termux, jalankan perintah contoh di atas, lalu salin CSV ke Downloads. Python/SQLite di Termux asli, Windows dan macOS belum diuji langsung dalam pengerjaan ini. Pengujian aktual dilakukan di Linux Python 3.12.16. Tidak perlu memasang package Python tambahan.

MIT license — lihat [LICENSE](LICENSE).
