from flask import Flask, request, jsonify, session, redirect, url_for, render_template
import mysql.connector
from datetime import datetime, timedelta, timezone, time as dt_time, date
from dateutil import tz
import re
from zoneinfo import ZoneInfo
import os
import os.path
import csv
import time
from decimal import Decimal
import json
from dotenv import load_dotenv
from authlib.integrations.flask_client import OAuth
from functools import wraps
import click
import hmac
import hashlib
import smtplib
import sys
from email.mime.text import MIMEText

import random

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))

MYSQL_HOST = os.getenv("MYSQL_HOST")
MYSQL_USER = os.getenv("MYSQL_USER")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD")
MYSQL_DATABASE = os.getenv("MYSQL_DATABASE")
APP_PASSWORD = os.getenv("APP_PASSWORD")
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")
CANADA_POST_API_KEY = os.getenv("CANADA_POST_API_KEY", '')
MAIL_USERNAME = os.getenv("MAIL_USERNAME")
MAIL_PASSWORD = os.getenv("MAIL_PASSWORD")
NOTIFY_EMAIL = os.getenv("NOTIFY_EMAIL")

used_colors = set()

def select_season():
    # Today's date
    today = date.today()
    
    # Define the start of each season
    seasons = [
        {"start": date(2026, 7, 1), "label": "2026-07-01"},
        {"start": date(2025, 7, 1), "label": "2025-07-01"},
        {"start": date(2024, 7, 1), "label": "2024-07-01"},
        {"start": date(2023, 7, 1), "label": "2023-07-01"}
    ]
    
    # Check which season today's date falls into.
    # Use April 30 as the cutover so that from May onward we default to the upcoming season.
    for season in seasons:
        season_end = date(season["start"].year + 1, 4, 30)
        if season["start"] <= today <= season_end:
            return season["label"]

    # Outside all defined seasons — return the most recent/upcoming one
    return seasons[0]["label"]

def dynamic_colors():
    while True:  # Keep trying until we find a new color
        r = random.randint(0, 255)
        g = random.randint(0, 255)
        b = random.randint(0, 255)
        color = f"rgb({r},{g},{b})"
        
        if color not in used_colors:
            used_colors.add(color)
            return color

default_timezone = ZoneInfo("America/New_York")

# Regex pattern for ISO 8601 datetime format with timezone
datetime_pattern = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}-\d{2}:\d{2}$"
# Regex pattern for ISO 8601 date format
date_pattern = r"^\d{4}-\d{2}-\d{2}$"


def parse_date(date_str):
    try:
        return datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        # Handles datetime with timezone
        return datetime.strptime(date_str[:10], "%Y-%m-%d")

def combine_events(events):
    combined_events = []
    i = 0
    while i < len(events):
        current_event = events[i]
        if current_event['title'] == 'Booked All Day':
            # Try to combine with following events
            j = i + 1
            while j < len(events):
                next_event = events[j]
                if next_event['title'] == 'Booked All Day' and current_event['end']  == next_event['start']:
                    # Extend the current event's end date to the next event's end date
                    current_event['end'] = next_event['end']
                    j += 1
                else:
                    break
            i = j
        else:
            i += 1
        combined_events.append(current_event)
    return combined_events

def check_string_format(s):
    if re.match(datetime_pattern, s):
        return "datetime with timezone"
    elif re.match(date_pattern, s):
        return "date only"
    else:
        return "unknown format"
    
def parse_date_with_timezone(date_str):
    """Parse a date string and return a timezone-aware datetime object."""
    # Assuming date_str is in ISO 8601 format; adjust parsing as needed
    return datetime.fromisoformat(date_str).replace(tzinfo=default_timezone)

def parse_date_utc(date_time):
    return date_time.replace(tzinfo=timezone.utc).isoformat()
    
def categorize_event_time(start_str, end_str):
    # Parse the ISO 8601 formatted strings into datetime objects
    start_dt = datetime.fromisoformat(start_str)
    end_dt = datetime.fromisoformat(end_str)

    # Define the category time ranges
    morning_start, morning_end = start_dt.replace(hour=9, minute=0), start_dt.replace(hour=12, minute=0)
    afternoon_start, afternoon_end = start_dt.replace(hour=13, minute=0), start_dt.replace(hour=17, minute=0)
    evening_start, evening_end = start_dt.replace(hour=18, minute=0), start_dt.replace(hour=22, minute=0)

    categories = set()

    # Check if the event spans morning, afternoon, or evening
    if start_dt < morning_end and end_dt > morning_start:
        categories.add("morning")
    if start_dt < afternoon_end and end_dt > afternoon_start:
        categories.add("afternoon")
    if start_dt < evening_end and end_dt > evening_start:
        categories.add("evening")

    # Determine if the event spans multiple categories
    if len(categories) > 1:
        return "spans " + ", ".join(categories)
    elif len(categories) == 1:
        return categories.pop()
    else:
        return "does not fall into the defined categories"
    
def get_fiscal_year_start(input_date):
    # Check if the month is before July (the start of the fiscal year)
    if input_date.month < 7:
        # If before July, the fiscal year would have started on July 1 of the previous year
        return date(input_date.year - 1, 7, 1)
    else:
        # Otherwise, it starts on July 1 of the current year
        return date(input_date.year, 7, 1)


app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", 'cW3(sP1;tJ4#mX2<sL6!uB1&zR0~gX4%')  # Needed for session management

# Keep users logged in for 30 days
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)

# Google OAuth setup
oauth = OAuth(app)
google = oauth.register(
    name='google',
    client_id=GOOGLE_CLIENT_ID,
    client_secret=GOOGLE_CLIENT_SECRET,
    server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
    client_kwargs={'scope': 'openid email profile'},
)

# --- Auditions Module Setup (optional) ---
# The auditions module is optional — the core site runs without it.
# If the 'auditions' package or its dependencies are missing (e.g. on a
# server that hasn't been set up for auditions yet), skip this whole block
# instead of crashing the entire app.
AUDITIONS_ENABLED = False
try:
    from flask_login import LoginManager, login_required
    from flask_mail import Mail
    from flask_wtf.csrf import CSRFProtect, CSRFError
    from auth.models import db, User
    from auth import auth_bp
    from auth.decorators import theatreaurora_required
    from auditions import auditions_bp
    from proxy import proxy_bp
    from proxy.models import ProxyMeeting, ProxySubmission  # noqa: F401 — ensure tables are registered
    from inventory import inventory_bp
    from inventory.models import InventoryItem  # noqa: F401 — ensure tables are registered
    from expenses import expenses_bp
    from expenses.models import ExpenseClaim  # noqa: F401 — ensure tables are registered
    from respectful_space import respectful_space_bp
    from respectful_space.models import RespectfulSpaceSignature  # noqa: F401 — ensure tables are registered

    # SQLAlchemy config
    app.config['SQLALCHEMY_DATABASE_URI'] = os.getenv('AUDITIONS_DB_URI')
    # Only add optional binds when the env var is actually set
    _binds = {}
    if os.getenv('INVENTORY_DB_URI'):
        _binds['inventory'] = os.getenv('INVENTORY_DB_URI')
    if _binds:
        app.config['SQLALCHEMY_BINDS'] = _binds
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

    # File upload config
    app.config['MAX_CONTENT_LENGTH'] = 20 * 1024 * 1024  # 20MB (supports multiple file uploads)
    UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'auditions', 'uploads')
    app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
    # Expense receipts are private: stored outside static/ and served only via
    # an access-checked route. Override with EXPENSES_UPLOAD_DIR on the server.
    app.config['EXPENSES_UPLOAD_DIR'] = os.getenv('EXPENSES_UPLOAD_DIR') or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), 'private', 'expense_receipts')

    # Flask-Mail config (Gmail SMTP)
    app.config['MAIL_SERVER'] = 'smtp.gmail.com'
    app.config['MAIL_PORT'] = 587
    app.config['MAIL_USE_TLS'] = True
    app.config['MAIL_USERNAME'] = os.getenv('MAIL_USERNAME')
    app.config['MAIL_PASSWORD'] = os.getenv('MAIL_PASSWORD')
    app.config['MAIL_DEFAULT_SENDER'] = os.getenv('MAIL_DEFAULT_SENDER', 'Theatre Aurora Auditions <auditions@theatreaurora.com>')

    # Initialize extensions
    db.init_app(app)

    login_manager = LoginManager(app)
    login_manager.login_view = 'auth.login'
    login_manager.login_message_category = 'info'

    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    mail = Mail(app)
    csrf = CSRFProtect(app)

    @app.errorhandler(CSRFError)
    def handle_csrf_error(e):
        from flask import jsonify
        return jsonify({'error': 'CSRF validation failed', 'detail': e.description}), 400

    # Register blueprints
    app.register_blueprint(auth_bp)
    app.register_blueprint(auditions_bp)
    app.register_blueprint(proxy_bp)
    app.register_blueprint(inventory_bp)
    app.register_blueprint(expenses_bp)
    app.register_blueprint(respectful_space_bp)
    from bulk_email import bulk_email_bp
    app.register_blueprint(bulk_email_bp)

    # CLI commands for auditions
    @app.cli.command('init-auditions-db')
    def init_auditions_db():
        """Create all auditions database tables."""
        with app.app_context():
            db.create_all()

    @app.cli.command('init-bulk-email-db')
    def init_bulk_email_db():
        """Create bulk email tables (sender accounts, campaigns, recipients)."""
        from bulk_email.models import SenderAccount, EmailCampaign, EmailRecipient  # noqa
        with app.app_context():
            db.create_all()
        click.echo('Bulk email tables created.')

    @app.cli.command('init-inventory-db')
    def init_inventory_db():
        """Create inventory database tables."""
        with app.app_context():
            db.create_all(bind_key='inventory')
        click.echo('Inventory database tables created.')

    @app.cli.command('upgrade-inventory-db')
    def upgrade_inventory_db():
        """Add new columns to inventory tables (safe to re-run)."""
        from sqlalchemy import text
        with app.app_context():
            engine = db.engines['inventory']
            with engine.connect() as conn:
                try:
                    conn.execute(text(
                        'ALTER TABLE inventory_items ADD COLUMN image_path VARCHAR(500)'
                    ))
                    conn.commit()
                    click.echo('Added image_path column.')
                except Exception as e:
                    if 'Duplicate column' in str(e):
                        click.echo('image_path column already exists — skipped.')
                    else:
                        raise

    @app.cli.command('add-inventory-manager-role')
    def add_inventory_manager_role():
        """Add inventory_manager to the users.role enum (safe to re-run)."""
        from sqlalchemy import text
        with app.app_context():
            engine = db.engine
            with engine.connect() as conn:
                conn.execute(text(
                    "ALTER TABLE users MODIFY COLUMN role ENUM("
                    "  'super_admin', 'auditions_creator', 'director', 'producer', 'stage_manager',"
                    "  'admin', 'viewer', 'actor', 'inventory_manager', 'no_rights'"
                    ") NOT NULL DEFAULT 'actor'"
                ))
                conn.commit()
            click.echo("inventory_manager role added (or already existed).")

    @app.cli.command('create-admin')
    @click.option('--email', prompt='Admin email')
    @click.option('--first-name', prompt='First name')
    @click.option('--last-name', prompt='Last name')
    def create_admin(email, first_name, last_name):
        """Create a super admin user. Signs in via Google."""
        with app.app_context():
            email = email.lower().strip()
            if User.query.filter_by(email=email).first():
                click.echo(f'Error: User with email {email} already exists.')
                return
            user = User(
                email=email,
                first_name=first_name.strip(),
                last_name=last_name.strip(),
                role='admin'
            )
            db.session.add(user)
            db.session.commit()
            click.echo(f'Admin user {first_name} {last_name} ({email}) created. They can sign in with Google.')

    @app.cli.command('create-viewer')
    @click.option('--email', prompt='Viewer email')
    @click.option('--first-name', prompt='First name')
    @click.option('--last-name', prompt='Last name')
    def create_viewer(email, first_name, last_name):
        """Legacy alias — creates a Stage Manager (read-only) user. Use create-staff instead."""
        with app.app_context():
            email = email.lower().strip()
            if User.query.filter_by(email=email).first():
                click.echo(f'Error: User with email {email} already exists.')
                return
            user = User(
                email=email,
                first_name=first_name.strip(),
                last_name=last_name.strip(),
                role='stage_manager'
            )
            db.session.add(user)
            db.session.commit()
            click.echo(f'Stage Manager {first_name} {last_name} ({email}) created. They can sign in with Google.')

    @app.cli.command('create-staff')
    @click.option('--email', prompt='Staff email')
    @click.option('--first-name', prompt='First name')
    @click.option('--last-name', prompt='Last name')
    @click.option('--role', prompt='Role',
                  type=click.Choice(['super_admin', 'auditions_creator', 'director',
                                     'producer', 'stage_manager', 'inventory_manager',
                                     'no_rights'], case_sensitive=False),
                  help='Staff role')
    def create_staff(email, first_name, last_name, role):
        """Create a staff user with a specific role. Signs in via Google.

        Roles and their permissions:
          super_admin         — full access, manage users and all shows
          auditions_creator   — create/edit shows, manage slots & registrations
          director            — evaluate auditions (notes, photos, tags, callbacks, status)
          producer            — download Excel/Word exports
          stage_manager       — view-only access to registrations
          inventory_manager   — inventory access only, no auditions visibility
          no_rights           — can log in but has no access (disabled)
        """
        with app.app_context():
            email = email.lower().strip()
            if User.query.filter_by(email=email).first():
                click.echo(f'Error: User with email {email} already exists.')
                return
            user = User(
                email=email,
                first_name=first_name.strip(),
                last_name=last_name.strip(),
                role=role.lower()
            )
            db.session.add(user)
            db.session.commit()
            role_labels = {
                'super_admin': 'Super Admin',
                'auditions_creator': 'Auditions Creator',
                'director': 'Director',
                'producer': 'Producer',
                'stage_manager': 'Stage Manager',
            }
            click.echo(
                f'{role_labels.get(role.lower(), role)} {first_name} {last_name} ({email}) created. '
                f'They can sign in with Google.'
            )

    @app.cli.command('set-role')
    @click.option('--email', prompt='User email')
    @click.option('--role', prompt='New role',
                  type=click.Choice(['super_admin', 'auditions_creator', 'director',
                                     'producer', 'stage_manager', 'inventory_manager',
                                     'actor', 'no_rights'], case_sensitive=False))
    def set_role(email, role):
        """Change an existing user's role."""
        with app.app_context():
            user = User.query.filter_by(email=email.lower().strip()).first()
            if not user:
                click.echo(f'Error: No user found with email {email}.')
                return
            old_role = user.role
            user.role = role.lower()
            db.session.commit()
            click.echo(f'Updated {user.first_name} {user.last_name}: {old_role} → {user.role}')

    @app.cli.command('delete-user')
    @click.option('--email', prompt='User email')
    @click.option('--confirm', is_flag=True, default=False,
                  help='Skip confirmation prompt')
    def delete_user(email, confirm):
        """Permanently delete a user and all their registrations."""
        from auditions.models import Registration, EmailLog
        with app.app_context():
            user = User.query.filter_by(email=email.lower().strip()).first()
            if not user:
                click.echo(f'Error: No user found with email {email}.')
                return

            reg_count = Registration.query.filter_by(user_id=user.id).count()
            click.echo(f'Found: {user.first_name} {user.last_name} ({user.role})')
            click.echo(f'  Registrations: {reg_count}')

            if not confirm:
                click.confirm(
                    f'Permanently delete {user.first_name} {user.last_name} and all their data?',
                    abort=True
                )

            # Delete email logs, then registrations, then user
            for reg in Registration.query.filter_by(user_id=user.id).all():
                EmailLog.query.filter_by(registration_id=reg.id).delete()
            Registration.query.filter_by(user_id=user.id).delete()
            db.session.delete(user)
            db.session.commit()
            click.echo(f'Deleted {user.first_name} {user.last_name} ({email}).')

    @app.cli.command('list-users')
    @click.option('--role', default=None, help='Filter by role (e.g. director, actor)')
    def list_users(role):
        """List all users, optionally filtered by role."""
        with app.app_context():
            q = User.query.order_by(User.role, User.last_name, User.first_name)
            if role:
                q = q.filter_by(role=role.lower())
            users = q.all()
            if not users:
                click.echo('No users found.')
                return
            click.echo(f'{"Role":<20} {"Name":<30} {"Email"}')
            click.echo('-' * 75)
            for u in users:
                click.echo(f'{u.role:<20} {u.first_name + " " + u.last_name:<30} {u.email}')

    @app.cli.command('reset-password')
    @click.option('--email', prompt='User email')
    @click.option('--password', prompt=True, hide_input=True, confirmation_prompt=True)
    def reset_password(email, password):
        """Reset the password for an actor user."""
        with app.app_context():
            user = User.query.filter_by(email=email.lower().strip()).first()
            if not user:
                click.echo(f'Error: No user found with email {email}.')
                return
            if user.is_staff:
                click.echo(f'Error: Staff accounts sign in via Google and do not have passwords.')
                return
            user.set_password(password)
            db.session.commit()
            click.echo(f'Password reset for {user.first_name} {user.last_name} ({user.email}).')

    @app.cli.command('send-reminders')
    @click.option('--dry-run', is_flag=True, default=False,
                  help='Print who would be emailed without actually sending.')
    def send_reminders(dry_run):
        """Send audition reminder emails to actors whose slot is tomorrow."""
        from datetime import date, timedelta
        from auditions.models import AuditionSlot, Registration, EmailLog
        from auditions.email import send_reminder_email

        with app.app_context():
            tomorrow = date.today() + timedelta(days=1)
            click.echo(f'Looking for auditions on {tomorrow.strftime("%A, %B %d, %Y")}...')

            slots = AuditionSlot.query.filter_by(date=tomorrow).all()
            if not slots:
                click.echo('No audition slots tomorrow. Nothing to send.')
                return

            sent = 0
            skipped = 0
            failed = 0

            for slot in slots:
                confirmed = Registration.query.filter_by(
                    slot_id=slot.id, status='confirmed'
                ).all()

                for reg in confirmed:
                    # Check if reminder already sent for this registration
                    already_sent = EmailLog.query.filter_by(
                        registration_id=reg.id,
                        email_type='reminder',
                        status='sent'
                    ).first()

                    if already_sent:
                        click.echo(f'  SKIP  {reg.user.email} — reminder already sent')
                        skipped += 1
                        continue

                    if dry_run:
                        click.echo(
                            f'  DRY   {reg.user.first_name} {reg.user.last_name} '
                            f'<{reg.user.email}> — '
                            f'{slot.start_time.strftime("%I:%M %p")}'
                        )
                        sent += 1
                    else:
                        success = send_reminder_email(reg)
                        if success:
                            click.echo(
                                f'  SENT  {reg.user.first_name} {reg.user.last_name} '
                                f'<{reg.user.email}> — '
                                f'{slot.start_time.strftime("%I:%M %p")}'
                            )
                            sent += 1
                        else:
                            click.echo(
                                f'  FAIL  {reg.user.email}',
                                err=True
                            )
                            failed += 1

            label = 'Would send' if dry_run else 'Sent'
            click.echo(f'\nDone. {label}: {sent}  Skipped: {skipped}  Failed: {failed}')

    AUDITIONS_ENABLED = True
except (ImportError, ModuleNotFoundError) as _auditions_err:
    import sys as _sys
    print(f"[Theatre_Info] Auditions module disabled: {_auditions_err}", file=_sys.stderr)
# --- End Auditions Module Setup ---

@app.route('/login')
def login_redirect():
    """Backward-compatibility redirect — old /login links go to the unified login page."""
    return redirect(url_for('auth.login'))

@app.route('/')
def home():
    return render_template('home.html')

def normalize_purchase_reason(raw):
    """Collapse the many historical wordings of the checkout 'how did you hear
    about us' dropdown (Ticket_Info.Dropdown_comments) into one set of categories.
    Returns None for blank/no answer."""
    if not raw or not raw.strip():
        return None
    v = raw.strip().lower().replace("''", "'")
    v = re.sub(r'^[a-z]\s*-\s*', '', v)  # strip 'a - ', 'b - ' option prefixes
    rules = [
        (('regular patron', 'subscriber'), 'Subscriber / Regular Patron'),
        (('member of theatre aurora',), 'Member of Theatre Aurora'),
        (('cast/crew', 'someone involved in the show'), 'Knows Cast/Crew'),
        (('previous show',), 'Saw a Previous Show'),
        (('referral', 'word of mouth'), 'Word of Mouth / Referral'),
        (('facebook',), 'Facebook'),
        (('instagram',), 'Instagram'),
        (('website', 'browsing online', 'online ad'), 'Website / Online'),
        (('newspaper', 'print ad'), 'Newspaper'),
        (('theatre sign', 'sign by theatre', 'roadside', 'driving by',
          'town of aurora event sign'), 'Sign / Driving By'),
        (('poster', 'postcard', 'flyer', 'business card', 'notice board'), 'Poster / Flyer'),
        (('newsletter',), 'Newsletter'),
        (('radio',), 'Radio Ad'),
    ]
    for needles, category in rules:
        if any(n in v for n in needles):
            return category
    return 'Other'

@app.route('/SeasonTotals')
@theatreaurora_required
def SeasonTotals():
    db = mysql.connector.connect(
        host=MYSQL_HOST,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=MYSQL_DATABASE
    )
    cursor = db.cursor()

    # Load available seasons from the DB first so we can use them as the default
    seasons_cursor = db.cursor()
    seasons_cursor.execute(
        "SELECT DATE_FORMAT(Season, '%Y-%m-%d') AS s FROM Theatre_Information.Ticket_Info GROUP BY Season ORDER BY Season DESC"
    )
    seasons = [row[0] for row in seasons_cursor.fetchall()]

    this_season = request.args.get('this_season', type=str)
    if this_season is None or this_season not in seasons:
        # Default to the most recent season actually in the database
        if seasons:
            return redirect(url_for('SeasonTotals', this_season=seasons[0]))

    shows_only = 1 if request.args.get('showsOnly', 'false') == 'true' else 0

    update_cursor = db.cursor()
    update_cursor.execute(
        "SELECT Update_date_time FROM Theatre_Information.Updates ORDER BY Update_date_time DESC LIMIT 1"
    )
    update_row = update_cursor.fetchone()
    formatted_update = update_row[0].strftime('%B %-d, %Y at %-I:%M %p') if update_row else 'Not available'

    cursor.callproc('GetSeasonShowTotals', (this_season, shows_only))
    for result in cursor.stored_results():
        show_rows = result.fetchall()

    # Previous season for comparison
    prev_season = seasons[seasons.index(this_season) + 1] if this_season in seasons and seasons.index(this_season) + 1 < len(seasons) else None
    prev_show_rows = []
    if prev_season:
        prev_cursor = db.cursor()
        prev_cursor.callproc('GetSeasonShowTotals', (prev_season, shows_only))
        for result in prev_cursor.stored_results():
            prev_show_rows = result.fetchall()

    # Subscription comparison for this season and previous season
    sub_seasons = [this_season] + ([prev_season] if prev_season else [])
    sub_query = """
        SELECT Season, Person_type_edited,
               SUM(subscriber_count) AS subscriber_count,
               SUM(sales) AS sales
        FROM (
            SELECT TI.Season, TI.Person_type_edited, TI.Subscription_package,
                   ROUND(SUM(TI.Item_count) / COUNT(DISTINCT TI.Show_name)) AS subscriber_count,
                   SUM(TI.Amount) AS sales
            FROM Theatre_Information.Ticket_Info TI
            WHERE TI.Season IN ({})
              AND TI.Subscription_package IS NOT NULL AND TI.Subscription_package != ''
              AND TI.Transaction_type != 'Reserve'
            GROUP BY TI.Season, TI.Person_type_edited, TI.Subscription_package
        ) per_package
        GROUP BY Season, Person_type_edited
        ORDER BY Season DESC,
            CASE Person_type_edited WHEN 'Regular' THEN 1 WHEN 'Senior' THEN 2 WHEN 'Student' THEN 3 ELSE 4 END
    """.format(','.join(['%s'] * len(sub_seasons)))
    sub_cursor = db.cursor()
    sub_cursor.execute(sub_query, sub_seasons)
    sub_raw = sub_cursor.fetchall()

    # Organise subscription data into dicts keyed by (season, person_type)
    sub_data = {}
    for row in sub_raw:
        sub_data[(row[0], row[1])] = {'count': int(row[2] or 0), 'sales': float(row[3] or 0)}

    # Tickets sold per day over the last 14 days, split by new vs returning patron
    daily_cursor = db.cursor()
    daily_cursor.execute("""
        SELECT DATE(TI.Purchase_date) AS sale_date,
               TI.Show_name,
               SUM(CASE WHEN first_buy.first_date >= DATE_SUB(CURDATE(), INTERVAL 14 DAY)
                        THEN TI.Item_count ELSE 0 END) AS new_tickets,
               SUM(CASE WHEN first_buy.first_date < DATE_SUB(CURDATE(), INTERVAL 14 DAY)
                        THEN TI.Item_count ELSE 0 END) AS returning_tickets
        FROM Theatre_Information.Ticket_Info TI
        JOIN (
            SELECT Customer, MIN(Purchase_date) AS first_date
            FROM Theatre_Information.Ticket_Info
            WHERE Transaction_type != 'Reserve'
              AND Item_count > 0
            GROUP BY Customer
        ) first_buy ON TI.Customer = first_buy.Customer
        WHERE TI.Season = %s
          AND TI.Transaction_type != 'Reserve'
          AND TI.Purchase_date >= DATE_SUB(CURDATE(), INTERVAL 14 DAY)
        GROUP BY DATE(TI.Purchase_date), TI.Show_name
        ORDER BY sale_date, TI.Show_name
    """, (this_season,))
    daily_raw = daily_cursor.fetchall()

    from collections import OrderedDict
    daily_show_names = []
    daily_by_date = OrderedDict()
    for sale_date, show_name, new_tickets, returning_tickets in daily_raw:
        if show_name not in daily_show_names:
            daily_show_names.append(show_name)
        if sale_date not in daily_by_date:
            daily_by_date[sale_date] = {}
        daily_by_date[sale_date][show_name] = {
            'new': int(new_tickets),
            'returning': int(returning_tickets),
            'total': int(new_tickets) + int(returning_tickets)
        }

    empty_show = {'new': 0, 'returning': 0, 'total': 0}
    daily_sales = []
    for d, counts in daily_by_date.items():
        day_new = sum(counts.get(s, empty_show)['new'] for s in daily_show_names)
        day_ret = sum(counts.get(s, empty_show)['returning'] for s in daily_show_names)
        daily_sales.append((d, counts, day_new, day_ret, day_new + day_ret))

    daily_show_totals = {}
    for s in daily_show_names:
        daily_show_totals[s] = {
            'new': sum(counts.get(s, empty_show)['new'] for counts in daily_by_date.values()),
            'returning': sum(counts.get(s, empty_show)['returning'] for counts in daily_by_date.values()),
            'total': sum(counts.get(s, empty_show)['total'] for counts in daily_by_date.values()),
        }

    # Why people are buying tickets — from the checkout dropdown survey
    def reason_totals(season):
        reason_cursor = db.cursor()
        reason_cursor.execute("""
            SELECT Dropdown_comments, SUM(Item_count)
            FROM Theatre_Information.Ticket_Info
            WHERE Season = %s
              AND Transaction_type != 'Reserve'
            GROUP BY Dropdown_comments
        """, (season,))
        totals = {}
        no_answer = 0
        for raw, tickets in reason_cursor.fetchall():
            tickets = int(tickets or 0)
            category = normalize_purchase_reason(raw)
            if category is None:
                no_answer += tickets
            else:
                totals[category] = totals.get(category, 0) + tickets
        return totals, no_answer

    cur_reasons, cur_no_answer = reason_totals(this_season)
    prev_reasons, prev_no_answer = ({}, 0)
    if prev_season:
        prev_reasons, prev_no_answer = reason_totals(prev_season)

    cur_answered = sum(cur_reasons.values())
    prev_answered = sum(prev_reasons.values())
    reason_rows = []
    for category in sorted(set(cur_reasons) | set(prev_reasons),
                           key=lambda c: -cur_reasons.get(c, 0)):
        cur_t = cur_reasons.get(category, 0)
        prev_t = prev_reasons.get(category, 0)
        reason_rows.append((
            category,
            cur_t, (cur_t / cur_answered * 100) if cur_answered else 0,
            prev_t, (prev_t / prev_answered * 100) if prev_answered else 0,
        ))
    reason_totals_row = (cur_answered, cur_no_answer, prev_answered, prev_no_answer)

    db.close()

    person_types = ['Regular', 'Senior', 'Student']

    def sub_row(season, pt):
        return sub_data.get((season, pt), {'count': 0, 'sales': 0.0})

    # Build subscription comparison list: [type, this_count, this_sales, prev_count, prev_sales]
    sub_rows = []
    for pt in person_types:
        cur_d = sub_row(this_season, pt)
        prev_d = sub_row(prev_season, pt) if prev_season else {'count': 0, 'sales': 0.0}
        sub_rows.append((pt, cur_d['count'], cur_d['sales'], prev_d['count'], prev_d['sales']))

    # Ticket type totals from show_rows for comparison
    def sum_col(rows, idx):
        return sum(r[idx] for r in rows)

    ticket_types = [
        ('Regular', 2),
        ('Senior', 3),
        ('Youth', 4),
    ]
    ticket_rows = []
    for label, idx in ticket_types:
        cur_v = sum_col(show_rows, idx)
        prev_v = sum_col(prev_show_rows, idx) if prev_show_rows else 0
        ticket_rows.append((label, cur_v, prev_v))
    ticket_totals = (sum_col(show_rows, 5), sum_col(prev_show_rows, 5) if prev_show_rows else 0)

    return render_template('SeasonTotals.html',
        formatted_update=formatted_update,
        this_season=this_season,
        prev_season=prev_season,
        seasons=seasons,
        show_rows=show_rows,
        shows_only=shows_only,
        ticket_rows=ticket_rows,
        ticket_totals=ticket_totals,
        sub_rows=sub_rows,
        daily_sales=daily_sales,
        daily_show_names=daily_show_names,
        daily_show_totals=daily_show_totals,
        reason_rows=reason_rows,
        reason_totals_row=reason_totals_row)

# @app.route('/TotalSales')
# def TotalSales():
#     Ticket_Data_DB = mysql.connector.connect(
#         host=MYSQL_HOST,
#         user=MYSQL_USER,
#         password=MYSQL_PASSWORD,
#         database=MYSQL_DATABASE
#     )

#     data = Ticket_Data_DB.cursor()

#     data.callproc('GetTicketTotals', ('2023-07-01',0))
#     for result in data.stored_results():
#         ticket_data = result.fetchall()

#     data.callproc('GetSeasonTotals', ('2023-07-01',0))
#     for result in data.stored_results():
#         season_data = result.fetchall()

#     data.callproc('GetSeasonTotals', ('2022-07-01',0))
#     for result in data.stored_results():
#         last_season_data = result.fetchall()
    
#     data.callproc('GetCommentsSeasonCount', ('2023-07-01',))
#     for result in data.stored_results():
#         comments_season_count = result.fetchall()

#     data.callproc('GetDayAverages')
#     for result in data.stored_results():
#         dayaverages = result.fetchall()

#     Subscription_Cursor = Ticket_Data_DB.cursor()
#     Subscription_Cursor.callproc('GetSubscriptions', ('2023-07-01',))
#     for result in Subscription_Cursor.stored_results():
#         subscription_data = result.fetchall()

#     Updates_Cursor = Ticket_Data_DB.cursor()
#     Updates_Cursor.execute("SELECT Update_date_time FROM Theatre_Information.Updates order by Update_date_time desc limit 1;")
#     update_data=Updates_Cursor.fetchall()
#     last_update = update_data[0][0] if update_data else 'Not available'
#     # Your code to fetch last_update from the database...

#     # Parse and format the datetime
    
#     # last_update is assumed to be a datetime.datetime object
#     formatted_update = last_update.strftime('%B %-d, %Y at %-I:%M %p')

#     # Then render the template with formatted_update

#     return render_template('TotalSales.html', data=ticket_data, season_data=season_data, last_season_data=last_season_data, subscription_data = subscription_data, formatted_update=formatted_update, comments_season_count=comments_season_count, dayaverages=dayaverages)

@app.route('/ShowDetail')
@theatreaurora_required
def GetShowDetail():
    show_name = request.args.get('show_name', default='', type=str)

    db = mysql.connector.connect(
        host=MYSQL_HOST,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=MYSQL_DATABASE
    )
    cursor = db.cursor()
    cursor.callproc('GetShowDetailData', [show_name])

    results = {}
    for i, result in enumerate(cursor.stored_results()):
        results[i] = result.fetchall()

    per_perf     = results.get(0, [])   # label, Regular, Senior, Youth, Total_Sold, Reserved
    totals       = results.get(1, [[0,0,0,0,0,0,0]])[0]  # Regular,Senior,Youth,Total_Sold,Reserved,Total_Booked,Perf_Count
    per_rev      = results.get(2, [])   # label, Revenue
    financials   = results.get(3, [[0,0,0,0,0]])[0]      # Revenue,Fees,Prod_costs,Rights,Net_income
    show_info    = results.get(4, [['Unknown','',None,None]])[0]  # Show_type,Season,Opening,Closing
    ranked_tkts  = results.get(5, [])   # Show_name, Total_Tickets, Rank_Num
    ranked_rev   = results.get(6, [])   # Show_name, Revenue, Rank_Num
    prev_data    = results.get(7, [[None,0,0,0]])[0]     # Prev_Show,Days_Diff,Prev_Tickets,Prev_Revenue
    all_tkts     = results.get(8, [])   # Show_name, Show_type, Total_Tickets, Rank_Num
    all_rev      = results.get(9, [])   # Show_name, Show_type, Revenue, Rank_Num

    cursor.execute("SELECT Update_date_time FROM Theatre_Information.Updates ORDER BY Update_date_time DESC LIMIT 1")
    update_row = cursor.fetchone()
    formatted_update = update_row[0].strftime('%B %-d, %Y at %-I:%M %p') if update_row else 'Not available'

    # Why people bought tickets to this show, with all-show shares for context
    reason_cursor = db.cursor()
    reason_cursor.execute("""
        SELECT Show_name = %s AS is_this_show, Dropdown_comments, SUM(Item_count)
        FROM Theatre_Information.Ticket_Info
        WHERE Transaction_type != 'Reserve'
        GROUP BY is_this_show, Dropdown_comments
    """, (show_name,))
    show_reasons, all_reasons = {}, {}
    show_no_answer = 0
    for is_this_show, raw, tickets in reason_cursor.fetchall():
        category = normalize_purchase_reason(raw)
        tickets = int(tickets or 0)
        if category is None:
            if is_this_show:
                show_no_answer = tickets
            continue
        all_reasons[category] = all_reasons.get(category, 0) + tickets
        if is_this_show:
            show_reasons[category] = show_reasons.get(category, 0) + tickets

    show_answered = sum(show_reasons.values())
    all_answered = sum(all_reasons.values())
    reason_rows = []
    for category in sorted(all_reasons, key=lambda c: (-show_reasons.get(c, 0), -all_reasons[c])):
        show_t = show_reasons.get(category, 0)
        reason_rows.append((
            category,
            show_t, (show_t / show_answered * 100) if show_answered else 0,
            (all_reasons[category] / all_answered * 100) if all_answered else 0,
        ))

    db.close()

    show_type    = show_info[0]
    opening_date = show_info[2]
    closing_date = show_info[3]
    total_sold   = int(totals[3]) if totals[3] else 0
    revenue      = float(financials[0]) if financials[0] else 0.0

    # Projected tickets/revenue (sold + reserved) for this show, taken from the
    # overall ranking results so the comparison boxes match the ranking tables.
    projected_tickets = next((int(r[2]) for r in all_tkts if r[0] == show_name and r[2] is not None), None)
    if projected_tickets is None:
        projected_tickets = int(totals[5]) if totals[5] else total_sold
    projected_revenue = next((float(r[2]) for r in all_rev if r[0] == show_name and r[2] is not None), None)
    if projected_revenue is None:
        projected_revenue = revenue + sum(float(r[2] or 0) for r in per_rev)

    # Compute messages
    now = datetime.now()
    is_before  = opening_date and now < opening_date
    is_running = opening_date and closing_date and opening_date <= now <= closing_date
    is_closed  = closing_date and now > closing_date

    avg_tickets = sum(float(r[1]) for r in ranked_tkts) / len(ranked_tkts) if ranked_tkts else 0
    avg_revenue = sum(float(r[1]) for r in ranked_rev)  / len(ranked_rev)  if ranked_rev  else 0
    top_ticket_show = ranked_tkts[0] if ranked_tkts else None
    top_revenue_show = ranked_rev[0] if ranked_rev else None

    if avg_tickets and avg_revenue:
        if is_before:
            phase = f"by this time before opening"
            verb  = "have sold"
        elif is_running:
            phase = f"at this point in their run"
            verb  = "have sold"
        else:
            phase = "in total"
            verb  = "sold"
        message1 = (
            f"Other shows of the type '{show_type}' {verb} an average of "
            f"{round(avg_tickets)} tickets and made ${avg_revenue:,.2f} {phase}. "
            f"'{show_name}' is at {round(projected_tickets/avg_tickets,1)}× average projected tickets "
            f"and {round(projected_revenue/avg_revenue,1)}× average projected revenue."
        )
    else:
        message1 = ''

    if top_ticket_show and top_revenue_show:
        if show_name == top_ticket_show[0]:
            message2 = f"'{show_name}' is the top-rated show for this category."
        else:
            pct_tkts = round(projected_tickets / float(top_ticket_show[1]) * 100, 1)
            pct_rev  = round(projected_revenue / float(top_revenue_show[1]) * 100, 1)
            message2 = (
                f"'{show_name}' is at {pct_tkts}% of the projected ticket sales and {pct_rev}% of "
                f"the projected revenue of the top-rated show in this category, '{top_ticket_show[0]}'."
            )
    else:
        message2 = ''

    prev_show, days_diff, prev_tickets, prev_revenue = prev_data
    if prev_show and prev_tickets and prev_revenue and float(prev_tickets) > 0 and float(prev_revenue) > 0:
        abs_days = abs(int(days_diff))
        if is_before:
            time_phrase = f"{abs_days} days before opening"
            comp_phrase = f"'{show_name}' is at {round(projected_tickets/float(prev_tickets),1)}× projected tickets and {round(projected_revenue/float(prev_revenue),1)}× projected revenue right now."
        elif is_running:
            time_phrase = f"{abs_days} days into their run"
            comp_phrase = f"'{show_name}' is at {round(projected_tickets/float(prev_tickets),1)}× projected tickets and {round(projected_revenue/float(prev_revenue),1)}× projected revenue right now."
        else:
            time_phrase = "by the same point in their run"
            comp_phrase = f"'{show_name}' ended at {round(projected_tickets/float(prev_tickets),1)}× projected tickets and {round(projected_revenue/float(prev_revenue),1)}× projected revenue."
        message3 = (
            f"The last show of type '{show_type}', '{prev_show}', had "
            f"{int(prev_tickets):,} projected tickets and ${float(prev_revenue):,.2f} in projected revenue {time_phrase}. "
            f"{comp_phrase}"
        )
    else:
        message3 = ''

    return render_template('ShowDetail.html',
        show_name=show_name,
        per_perf=per_perf,
        totals=totals,
        per_rev=per_rev,
        financials=financials,
        show_info=show_info,
        ranked_tkts=ranked_tkts,
        ranked_rev=ranked_rev,
        all_tkts=all_tkts,
        all_rev=all_rev,
        formatted_update=formatted_update,
        message1=message1,
        message2=message2,
        message3=message3,
        reason_rows=reason_rows,
        show_answered=show_answered,
        show_no_answer=show_no_answer,
    )

# @app.route('/Check_Calendar')
# def Check_Calendar():

#     # Specify the path to your CSV file
#     csv_file_path = 'events.csv'  # Make sure to adjust this to your CSV file's actual path

#     # Initialize an empty list to store the data
#     events = []

#     # Open and read the CSV file
#     with open(csv_file_path, mode='r', newline='') as file:
#         reader = csv.DictReader(file)
        
#         # Iterate over each row in the CSV and add it to the list
#         for row in reader:
#             # If 'allDay' exists in the row, convert its string representation back to a boolean
#             if 'allDay' in row:
#                 row['allDay'] = row['allDay'].lower() == 'true'
#             events.append(row)

#     return render_template('Check_Calendar.html', events=events)


# ---------------------------------------------------------------------------
# Unsubscribe helpers
# ---------------------------------------------------------------------------

def generate_unsubscribe_token(email):
    """Return a permanent HMAC-SHA256 token for the given email address."""
    secret = app.config['SECRET_KEY'].encode()
    return hmac.new(secret, email.lower().strip().encode(), hashlib.sha256).hexdigest()

def send_unsubscribe_notification(email):
    """Email NOTIFY_EMAIL to say someone unsubscribed. Silently skips if not configured."""
    if not MAIL_USERNAME or not MAIL_PASSWORD or not NOTIFY_EMAIL:
        return
    try:
        msg = MIMEText(
            f"{email} has unsubscribed from Theatre Aurora emails.\n\n"
            f"To re-add them, go to the Our People page and use the "
            f"Re-subscribe button at the bottom."
        )
        msg['Subject'] = f"Theatre Aurora: Unsubscribe — {email}"
        msg['From'] = MAIL_USERNAME
        msg['To'] = NOTIFY_EMAIL
        with smtplib.SMTP('smtp.gmail.com', 587) as server:
            server.starttls()
            server.login(MAIL_USERNAME, MAIL_PASSWORD)
            server.send_message(msg)
    except Exception as e:
        print(f"[Theatre_Info] Notification email failed: {e}", file=sys.stderr)


@app.route('/unsubscribe', methods=['GET', 'POST'])
def unsubscribe_page():
    """Public unsubscribe page — no login required."""
    db = mysql.connector.connect(
        host=MYSQL_HOST, user=MYSQL_USER,
        password=MYSQL_PASSWORD, database=MYSQL_DATABASE
    )
    cursor = db.cursor()

    # --- One-click via link: /unsubscribe?email=x&token=y ---
    email_param = request.args.get('email', '').strip().lower()
    token_param = request.args.get('token', '')
    if email_param and token_param:
        expected = generate_unsubscribe_token(email_param)
        if hmac.compare_digest(token_param, expected):
            cursor.execute(
                "INSERT IGNORE INTO Unsubscribed (email) VALUES (%s)", (email_param,)
            )
            db.commit()
            new_entry = cursor.rowcount > 0
            db.close()
            if new_entry:
                send_unsubscribe_notification(email_param)
            return render_template('unsubscribe.html',
                confirmed=True, already=not new_entry, email=email_param)
        db.close()
        return render_template('unsubscribe.html', error=True)

    # --- Form submission ---
    if request.method == 'POST':
        email_form = request.form.get('email', '').strip().lower()
        if email_form:
            cursor.execute(
                "INSERT IGNORE INTO Unsubscribed (email) VALUES (%s)", (email_form,)
            )
            db.commit()
            new_entry = cursor.rowcount > 0
            db.close()
            if new_entry:
                send_unsubscribe_notification(email_form)
            return render_template('unsubscribe.html',
                confirmed=True, already=not new_entry, email=email_form)
        db.close()
        return render_template('unsubscribe.html', error_empty=True)

    db.close()
    return render_template('unsubscribe.html', prefill=email_param)


@app.route('/resubscribe', methods=['POST'])
@theatreaurora_required
def resubscribe():
    """Admin-only: remove someone from the Unsubscribed table."""
    email = request.form.get('email', '').strip().lower()
    if email:
        db = mysql.connector.connect(
            host=MYSQL_HOST, user=MYSQL_USER,
            password=MYSQL_PASSWORD, database=MYSQL_DATABASE
        )
        cursor = db.cursor()
        cursor.execute("DELETE FROM Unsubscribed WHERE email = %s", (email,))
        db.commit()
        db.close()
    return redirect(url_for('OurPeople'))


# ---------------------------------------------------------------------------

@app.route('/OurPeople')
@theatreaurora_required
def OurPeople():
    db = mysql.connector.connect(
        host=MYSQL_HOST,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=MYSQL_DATABASE
    )
    cursor = db.cursor()

    # Get all patrons who have role data ( // in Notes) or are on the Volunteers mailing list
    cursor.execute("""
        SELECT First_name, Last_name, Email, Notes, Marketing_Lists
        FROM Patrons
        WHERE Notes LIKE '%//%'
           OR Marketing_Lists LIKE '%Volunteers%'
        ORDER BY Last_name, First_name
    """)
    rows = cursor.fetchall()

    # Get show-to-season mapping from Ticket_Info
    cursor.execute("""
        SELECT DISTINCT Show_name, Season
        FROM Ticket_Info
        ORDER BY Season DESC, Show_name
    """)
    ticket_shows = cursor.fetchall()

    # Get last update time
    cursor.execute("SELECT Update_date_time FROM Updates ORDER BY Update_date_time DESC LIMIT 1")
    update_data = cursor.fetchall()
    last_update = update_data[0][0] if update_data else None
    formatted_update = last_update.strftime('%B %-d, %Y at %-I:%M %p') if last_update else 'Not available'

    # Get unsubscribed emails
    cursor.execute("SELECT email, unsubscribed_date FROM Unsubscribed ORDER BY unsubscribed_date DESC")
    unsubscribed_rows = cursor.fetchall()
    unsubscribed_emails = {r[0].lower().strip() for r in unsubscribed_rows}
    unsubscribed_list = [{'email': r[0], 'date': r[1].strftime('%B %-d, %Y') if r[1] else ''} for r in unsubscribed_rows]

    db.close()

    # Build a lookup: show name -> season label
    # Use case-insensitive, substring matching for fuzzy matching
    show_season_map = {}
    for ticket_show, season in ticket_shows:
        show_season_map[ticket_show] = season

    def get_season_label(season_date):
        """Convert a season start date to a 'YYYY-YYYY' label.
        Seasons can start as early as May, so use month >= 5 as the cutoff."""
        if isinstance(season_date, str):
            from dateutil.parser import parse
            season_date = parse(season_date)
        year = season_date.year
        month = season_date.month
        if month >= 5:
            return f"{year}-{year + 1}"
        else:
            return f"{year - 1}-{year}"

    def find_season_for_show(show_name):
        """Match a show name from Notes to a season via Ticket_Info."""
        show_lower = show_name.lower()
        # Exact match first
        for ticket_show, season in show_season_map.items():
            if ticket_show.lower() == show_lower:
                return get_season_label(season)
        # Substring match (Notes show name contained in Ticket_Info name or vice versa)
        for ticket_show, season in show_season_map.items():
            if show_lower in ticket_show.lower() or ticket_show.lower() in show_lower:
                return get_season_label(season)
        return "Other"

    # Parse Notes into structured role data — one row per person, all roles combined
    table_rows = []
    all_roles = set()
    all_shows = set()
    show_to_season = {}

    for first_name, last_name, email, notes, marketing_lists in rows:
        roles = []
        if notes:
            for line in notes.split('\n'):
                if '//' in line:
                    parts = line.split('//', 1)
                    show = parts[0].strip()
                    role = parts[1].strip()
                    season = find_season_for_show(show)
                    roles.append({'show': show, 'role': role})
                    all_roles.add(role)
                    all_shows.add(show)
                    show_to_season[show] = season
        ml = marketing_lists or ''
        is_volunteer = 'Volunteers' in [item.strip() for item in ml.split(';')]
        email_clean = (email or '').strip().lower()
        is_unsubscribed = email_clean in unsubscribed_emails
        if roles or is_volunteer:
            table_rows.append({
                'first_name': first_name or '',
                'last_name': last_name or '',
                'email': email or '',
                'roles': roles,
                'all_roles': ','.join(r['role'] for r in roles),
                'all_shows': ','.join(r['show'] for r in roles),
                'is_volunteer': is_volunteer,
                'is_unsubscribed': is_unsubscribed,
                'unsubscribe_token': generate_unsubscribe_token(email_clean) if email_clean else '',
            })

    # Sort by last name, first name
    table_rows.sort(key=lambda r: (r['last_name'].lower(), r['first_name'].lower()))

    # Group shows by season, sorted with most recent season first
    seasons = {}
    for show, season in show_to_season.items():
        if season not in seasons:
            seasons[season] = []
        seasons[season].append(show)
    for season in seasons:
        seasons[season].sort()
    sorted_seasons = sorted(seasons.keys(), reverse=True)
    shows_by_season = [(s, seasons[s]) for s in sorted_seasons]

    return render_template('OurPeople.html',
        table_rows=table_rows,
        all_roles=sorted(all_roles),
        shows_by_season=shows_by_season,
        formatted_update=formatted_update,
        unsubscribed_list=unsubscribed_list,
    )


if __name__ == '__main__':
    app.run(debug=True)
