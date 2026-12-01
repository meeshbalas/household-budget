import csv
import io
import os
import re
import secrets
import sqlite3
from datetime import date
from functools import wraps
from pathlib import Path

from flask import Flask, Response, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

CATEGORIES = ('Housing', 'Groceries', 'Transport', 'Dining', 'Utilities', 'Entertainment', 'Other')
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, password TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS households (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, owner INTEGER NOT NULL REFERENCES users(id),
    monthly_limit INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS members (
    household INTEGER REFERENCES households(id), user INTEGER REFERENCES users(id),
    PRIMARY KEY(household, user)
);
CREATE TABLE IF NOT EXISTS invites (
    token TEXT PRIMARY KEY, household INTEGER NOT NULL REFERENCES households(id),
    expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY, household INTEGER NOT NULL REFERENCES households(id),
    author INTEGER NOT NULL REFERENCES users(id), description TEXT NOT NULL,
    category TEXT NOT NULL, cents INTEGER NOT NULL, spent TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS expense_month ON expenses(household, spent);
"""


def create_app(config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.update(
        SECRET_KEY=os.getenv('BUDGET_SECRET_KEY') or secrets.token_hex(32),
        DATABASE=os.getenv('BUDGET_DATABASE') or str(Path(app.instance_path) / 'budget.sqlite3'),
        SESSION_COOKIE_SECURE=os.getenv('BUDGET_SECURE_COOKIE') == '1',
        SESSION_COOKIE_SAMESITE='Lax',
        MAX_CONTENT_LENGTH=16_384,
    )
    app.config.update(config or {})
    Path(app.config['DATABASE']).parent.mkdir(parents=True, exist_ok=True)

    def db():
        if 'db' not in g:
            g.db = sqlite3.connect(app.config['DATABASE'])
            g.db.row_factory = sqlite3.Row
            g.db.execute('PRAGMA foreign_keys = ON')
        return g.db

    with app.app_context():
        db().executescript(SCHEMA)

    @app.teardown_appcontext
    def close_db(_error):
        connection = g.pop('db', None)
        if connection is not None:
            connection.close()

    @app.before_request
    def protect_forms():
        if 'csrf' not in session:
            session['csrf'] = secrets.token_urlsafe(32)
        if request.method == 'POST' and not secrets.compare_digest(
            session['csrf'].encode(), request.form.get('csrf', '').encode()
        ):
            abort(400, 'Invalid form token. Reload the page and try again.')

    def signed_in(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if 'user' not in session:
                return redirect(url_for('auth', mode='login'))
            return view(*args, **kwargs)
        return wrapped

    def household_for(user, household_id):
        result = db().execute(
            'SELECT h.* FROM households h JOIN members m ON m.household = h.id '
            'WHERE m.user = ? AND h.id = ?', (user, household_id)
        ).fetchone()
        if result is None:
            abort(404)
        return result

    def active_month():
        month = request.args.get('month', date.today().strftime('%Y-%m'))
        try:
            if len(month) != 7 or date.fromisoformat(month + '-01').strftime('%Y-%m') != month:
                raise ValueError
        except ValueError:
            abort(400, 'Choose a valid month.')
        return month

    def expenses(household_id, month):
        return db().execute(
            'SELECT * FROM expenses WHERE household = ? AND spent LIKE ? ORDER BY spent DESC, id DESC',
            (household_id, month + '-%'),
        ).fetchall()

    @app.template_filter('money')
    def money(cents):
        return f'${cents / 100:,.2f}' if cents >= 0 else f'-${-cents / 100:,.2f}'

    @app.route('/auth/<mode>', methods=['GET', 'POST'])
    def auth(mode):
        if mode not in ('login', 'register'):
            abort(404)
        if request.method == 'POST':
            email = request.form.get('email', '').strip().lower()
            password = request.form.get('password', '')
            if mode == 'register':
                if len(email) > 254 or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', email) or not 12 <= len(password) <= 128:
                    flash('Enter a valid email and a password with 12 to 128 characters.')
                else:
                    try:
                        with db():
                            user = db().execute(
                                'INSERT INTO users(email, password) VALUES (?, ?)',
                                (email, generate_password_hash(password)),
                            ).lastrowid
                        return enter(user)
                    except sqlite3.IntegrityError:
                        flash('Unable to register with that email. Try signing in.')
            else:
                user = db().execute('SELECT * FROM users WHERE email = ?', (email,)).fetchone()
                if user and len(password) <= 128 and check_password_hash(user['password'], password):
                    return enter(user['id'])
                flash('Email or password is incorrect.')
        return render_template('auth.html', mode=mode)

    def enter(user):
        session.clear()
        session['user'] = user
        return redirect(url_for('index'))

    @app.post('/logout')
    def logout():
        session.clear()
        return redirect(url_for('auth', mode='login'))

    @app.get('/')
    @signed_in
    def index():
        homes = db().execute(
            'SELECT h.* FROM households h JOIN members m ON m.household = h.id WHERE m.user = ? ORDER BY h.id',
            (session['user'],),
        ).fetchall()
        return render_template('index.html', homes=homes)

    @app.post('/households')
    @signed_in
    def create_household():
        name = request.form.get('name', '').strip()
        limit = parse_amount(request.form.get('limit', ''))
        if not 1 <= len(name) <= 80 or limit is None:
            flash('Enter a household name and a valid monthly budget.')
            return redirect(url_for('index'))
        user = session['user']
        with db():
            household = db().execute(
                'INSERT INTO households(name, owner, monthly_limit) VALUES (?, ?, ?)', (name, user, limit)
            ).lastrowid
            db().execute('INSERT INTO members VALUES (?, ?)', (household, user))
        return redirect(url_for('dashboard', household_id=household))

    @app.post('/join')
    @signed_in
    def join():
        token = request.form.get('code', '').strip()
        with db():
            invite = db().execute(
                "DELETE FROM invites WHERE token = ? AND expires > unixepoch() RETURNING household", (token,)
            ).fetchone()
            if invite:
                db().execute('INSERT OR IGNORE INTO members VALUES (?, ?)', (invite['household'], session['user']))
                return redirect(url_for('dashboard', household_id=invite['household']))
        flash('That invite expired or was already used.')
        return redirect(url_for('index'))

    @app.get('/households/<int:household_id>')
    @signed_in
    def dashboard(household_id):
        home = household_for(session['user'], household_id)
        month = active_month()
        entries = expenses(household_id, month)
        by_category = {category: 0 for category in CATEGORIES}
        for entry in entries:
            by_category[entry['category']] += entry['cents']
        total = sum(by_category.values())
        return render_template(
            'dashboard.html', home=home, month=month, entries=entries, total=total,
            categories=by_category, today=date.today().isoformat(),
            member_count=db().execute('SELECT count(*) FROM members WHERE household = ?', (household_id,)).fetchone()[0],
        )

    @app.post('/households/<int:household_id>/manage')
    @signed_in
    def manage(household_id):
        home = household_for(session['user'], household_id)
        if home['owner'] != session['user']:
            abort(403)
        month = active_month()
        with db():
            if request.form.get('action') == 'invite':
                token = secrets.token_urlsafe(24)
                db().execute("DELETE FROM invites WHERE expires <= unixepoch()")
                db().execute("INSERT INTO invites VALUES (?, ?, unixepoch() + 86400)", (token, household_id))
                flash('Single-use invite code (valid for 24 hours): ' + token)
            else:
                limit = parse_amount(request.form.get('limit', ''))
                if limit is None:
                    flash('Enter a valid monthly budget.')
                else:
                    db().execute('UPDATE households SET monthly_limit = ? WHERE id = ?', (limit, household_id))
                    flash('Monthly budget updated.')
        return redirect(url_for('dashboard', household_id=household_id, month=month))

    @app.post('/households/<int:household_id>/expenses')
    @signed_in
    def add_expense(household_id):
        household_for(session['user'], household_id)
        month = active_month()
        description = request.form.get('description', '').strip()
        category = request.form.get('category', '')
        cents = parse_amount(request.form.get('amount', ''))
        spent = request.form.get('spent', '')
        try:
            valid_date = date.fromisoformat(spent).isoformat() == spent
        except ValueError:
            valid_date = False
        if not valid_date or not cents or category not in CATEGORIES or not 1 <= len(description) <= 120:
            flash('Enter a description, category, date, and positive amount.')
            return redirect(url_for('dashboard', household_id=household_id, month=month))
        with db():
            db().execute(
                'INSERT INTO expenses(household, author, description, category, cents, spent) VALUES (?, ?, ?, ?, ?, ?)',
                (household_id, session['user'], description, category, cents, spent),
            )
        return redirect(url_for('dashboard', household_id=household_id, month=spent[:7]))

    @app.post('/households/<int:household_id>/expenses/<int:expense_id>/delete')
    @signed_in
    def delete_expense(household_id, expense_id):
        user = session['user']
        home = household_for(user, household_id)
        month = active_month()
        with db():
            deleted = db().execute(
                'DELETE FROM expenses WHERE id = ? AND household = ? AND (author = ? OR ? = ?)',
                (expense_id, household_id, user, user, home['owner']),
            ).rowcount
            if not deleted:
                abort(404)
        return redirect(url_for('dashboard', household_id=household_id, month=month))

    @app.get('/households/<int:household_id>/export')
    @signed_in
    def export(household_id):
        household_for(session['user'], household_id)
        month = active_month()
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(('Date', 'Description', 'Category', 'Amount (CAD)'))
        for entry in expenses(household_id, month):
            description = entry['description']
            if description.lstrip()[:1] in ('=', '+', '-', '@') or description.startswith(('\t', '\r', '\n')):
                description = "'" + description
            writer.writerow((entry['spent'], description, entry['category'], f"{entry['cents'] / 100:.2f}"))
        return Response(output.getvalue(), mimetype='text/csv', headers={
            'Content-Disposition': f'attachment; filename="expenses-{month}.csv"',
            'Cache-Control': 'no-store',
        })

    return app


def parse_amount(value):
    if not re.fullmatch(r'[0-9]{1,7}(\.[0-9]{1,2})?', value.strip()):
        return None
    whole, _, fraction = value.strip().partition('.')
    return int(whole) * 100 + int(fraction.ljust(2, '0'))
