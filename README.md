# Common Cents

A shared household expense tracker built with Flask and SQLite. Create an account, set a recurring monthly budget in CAD, and share a single-use invite code with another member. Both members can record expenses, review monthly totals, and export expenses as CSV.

## Run locally

Requires Python 3.11+ and SQLite 3.38+.

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
flask --app app run
```

Open http://127.0.0.1:5000. The app creates its database in `instance/budget.sqlite3`. On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`.

## Try sharing a budget

1. Register and create a household with a monthly budget.
2. Generate an invite code under Household settings.
3. In a private browser window, register a second account and paste the code under Join a household.
4. Add an expense from either account. Both accounts can view the same month and download its CSV.

Invite codes expire after 24 hours. The owner can update the budget and delete any expense. Members can delete expenses they recorded.

## Run with Waitress

For an HTTPS deployment behind a reverse proxy, set `BUDGET_SECRET_KEY` to a stable, randomly generated secret, `BUDGET_SECURE_COOKIE=1`, and `BUDGET_DATABASE` to a database path on persistent storage. Run `waitress-serve --listen=127.0.0.1:5000 --call app:create_app`. Use one application host for the SQLite database. For local development, the default session secret is regenerated on restart.
