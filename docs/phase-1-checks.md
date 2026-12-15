# Phase 1 security and integration checks

## Local development

Run these commands from the project directory with the development environment active.

```powershell
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe manage.py test
```

## Local demo

Start the app from the project directory.

```powershell
.\.venv\Scripts\python.exe manage.py runserver
```

Open [FleetLedger](http://127.0.0.1:8000/) and use the same address throughout the demo. Local HTTP works with the default settings.

Django uses one `sessionid` cookie to identify the browser session. The database session holds the CSRF secret and temporary messages. Sign out to end the authenticated session.

## Integration checks

Use test companies and sample records. Keep pilot data separate.

1. Verify that a manager sees only assigned vehicles. Suspend the company and confirm that existing staff sessions lose report downloads and write access.
2. Check a vehicle day with BDT 12,000 income, 3,000 road costs, 2,500 fuel and 1,000 garage costs. Expect 5,500 operating profit, 540 manager commission at 6% and 1,950 driver commission at 30%. With no other activity the finalized company net profit is 3,010.
3. Correct a garage bill between review and finalization. The old confirmation must fail until the admin reviews the updated month.
4. On an isolated database, use two sessions to submit the same expense form, payroll confirmation and payment confirmation concurrently. Verify one expense, one payroll run, one month lock and one payment. Check that payment leaves the finalized profit unchanged.
