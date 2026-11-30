import os

from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, g
import pymysql
from dateutil.relativedelta import relativedelta
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import base64
from io import BytesIO
from datetime import datetime, timedelta
from functools import wraps
from decimal import Decimal, ROUND_HALF_UP
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.local import LocalProxy
from markupsafe import escape

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    # python-dotenv is optional; the environment can be populated any way you like.
    pass


# ========== Configuration ==========
# Every credential is read from the environment so that nothing secret is ever
# committed. See .env.example for the full list and README.md for setup.
DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "localhost"),
    "port": int(os.environ.get("DB_PORT", 3306)),
    "user": os.environ.get("DB_USER", "airticket"),
    "password": os.environ.get("DB_PASSWORD", ""),
    "database": os.environ.get("DB_NAME", "onlineairticketreservationsystem"),
    "charset": "utf8mb4",
}

app = Flask(__name__)

_secret = os.environ.get("SECRET_KEY")
if not _secret:
    if os.environ.get("FLASK_ENV") == "production":
        raise RuntimeError(
            "SECRET_KEY must be set in the environment when running in production."
        )
    # Development fallback: a fresh random key each start. Sessions do not
    # survive a restart, which is the desired behaviour locally.
    _secret = os.urandom(32).hex()
app.secret_key = _secret


# ========== Password hashing ==========
# Passwords are stored as salted PBKDF2-SHA256 hashes. The previous version of
# this app hashed with unsalted MD5 inside the SQL statement, which is
# reversible via rainbow tables and shares one hash across identical passwords.
def hash_password(plaintext):
    """Return a salted hash suitable for storing in the password column."""
    return generate_password_hash(plaintext, method='pbkdf2:sha256')


def verify_password(plaintext, stored_hash):
    """Check a submitted password against a stored salted hash."""
    if not plaintext or not stored_hash:
        return False
    return check_password_hash(stored_hash, plaintext)


# ========== Connecting to database ==========
def get_db_connection():
    """Open a new connection using the environment-provided configuration."""
    return pymysql.connect(cursorclass=pymysql.cursors.DictCursor, **DB_CONFIG)


def request_db_connection():
    # Each request owns its connection and transaction, including AJAX requests.
    if 'db' not in g:
        g.db = pymysql.connect(**DB_CONFIG)
    return g.db


conn = LocalProxy(request_db_connection)


@app.teardown_appcontext
def close_db_connection(error=None):
    database = g.pop('db', None)
    if database is not None:
        try:
            database.rollback()
        finally:
            database.close()


def require_role(role):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get('username'):
                return redirect(url_for('login'))
            if session.get('identity') != role:
                return 'Unauthorized', 403
            return view(*args, **kwargs)
        return wrapped
    return decorator


def staff_permissions(values):
    permissions = set()
    for value in values:
        if value == 'AdminOperator':
            permissions.update(('Admin', 'Operator'))
        elif value in ('Admin', 'Operator'):
            permissions.add(value)
    return sorted(permissions)


class BookingError(ValueError):
    """A booking cannot proceed because of its input or current availability."""


class DuplicateBooking(BookingError):
    def __init__(self, price):
        super().__init__('You already have a ticket for this flight.')
        self.price = price


def search_bookable_flights(agent_email=None):
    conditions = ["f.departure_time > %s", "LOWER(f.status) = 'upcoming'"]
    params = [datetime.now() + timedelta(hours=3)]
    if agent_email:
        conditions.append("""EXISTS (
            SELECT 1 FROM booking_agent_work_for w
            WHERE w.email = %s AND w.airline_name = f.airline_name
        )""")
        params.append(agent_email)
    for field, condition in (
        ('departure_city', 'f.departure_airport IN (SELECT airport_name FROM airport WHERE airport_city = %s)'),
        ('departure_airport', 'f.departure_airport = %s'),
        ('arrival_city', 'f.arrival_airport IN (SELECT airport_name FROM airport WHERE airport_city = %s)'),
        ('arrival_airport', 'f.arrival_airport = %s'),
    ):
        value = request.form.get(field, '').strip()
        if value and value != 'all':
            conditions.append(condition)
            params.append(value)
    flight_date = request.form.get('flight_date', '').strip()
    if flight_date:
        try:
            datetime.strptime(flight_date, '%Y-%m-%d')
        except ValueError:
            raise BookingError('Please enter a valid travel date.')
        conditions.append('DATE(f.departure_time) = %s')
        params.append(flight_date)
    query = """
        SELECT f.*, GREATEST(a.seats - (
            SELECT COUNT(*) FROM ticket t
            WHERE t.airline_name = f.airline_name AND t.flight_num = f.flight_num
        ), 0) AS remaining_seats
        FROM flight f JOIN airplane a
          ON a.airline_name = f.airline_name AND a.airplane_id = f.airplane_id
        WHERE """ + ' AND '.join(conditions) + ' ORDER BY f.departure_time'
    with conn.cursor(pymysql.cursors.DictCursor) as cursor:
        cursor.execute(query, params)
        return cursor.fetchall()


def book_ticket(customer_email, airline_name, flight_num, agent_email=None, allow_duplicate=False):
    if not customer_email or not airline_name or not flight_num:
        raise BookingError('Customer, airline, and flight number are required.')
    # Lock the flight and customer while checking capacity and spending balance.
    # Ticket, purchase, and balance changes must commit or roll back together.
    conn.begin()
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute("""
                SELECT f.price, f.departure_time, f.status, a.seats
                FROM flight f JOIN airplane a
                  ON a.airline_name = f.airline_name AND a.airplane_id = f.airplane_id
                WHERE f.airline_name = %s AND f.flight_num = %s
                FOR UPDATE
            """, (airline_name, flight_num))
            flight = cursor.fetchone()
            if not flight:
                raise BookingError('Flight not found.')
            if (flight['status'].lower() != 'upcoming'
                    or flight['departure_time'] <= datetime.now() + timedelta(hours=3)):
                raise BookingError('This flight is no longer available for booking.')

            agent_id = None
            if agent_email:
                cursor.execute("""
                    SELECT b.booking_agent_id FROM booking_agent b
                    JOIN booking_agent_work_for w ON w.email = b.email
                    WHERE b.email = %s AND w.airline_name = %s
                    FOR UPDATE
                """, (agent_email, airline_name))
                agent = cursor.fetchone()
                if not agent:
                    raise BookingError('You are not authorized to book flights for this airline.')
                agent_id = agent['booking_agent_id']

            cursor.execute('SELECT balance FROM customer WHERE email = %s FOR UPDATE', (customer_email,))
            customer = cursor.fetchone()
            if not customer:
                raise BookingError('Customer not found.')
            price = Decimal(str(flight['price']))
            charge = (price * (Decimal('1.1') if agent_email else Decimal('1'))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            if customer['balance'] is None or Decimal(str(customer['balance'])) < charge:
                raise BookingError('Insufficient balance.')

            cursor.execute("""
                SELECT COUNT(*) AS sold FROM ticket
                WHERE airline_name = %s AND flight_num = %s
            """, (airline_name, flight_num))
            if cursor.fetchone()['sold'] >= flight['seats']:
                raise BookingError('No available seats for this flight.')
            cursor.execute("""
                SELECT ticket_id FROM ticket
                WHERE customer_email = %s AND airline_name = %s AND flight_num = %s
            """, (customer_email, airline_name, flight_num))
            if cursor.fetchone() and not allow_duplicate:
                if agent_email:
                    raise BookingError('Customer already has a ticket for this flight.')
                raise DuplicateBooking(price)

            cursor.execute("""
                INSERT INTO ticket (airline_name, flight_num, customer_email, booking_agent_email)
                VALUES (%s, %s, %s, %s)
            """, (airline_name, flight_num, customer_email, agent_email))
            ticket_id = cursor.lastrowid
            cursor.execute("""
                INSERT INTO purchases (ticket_id, customer_email, booking_agent_id, purchase_date)
                VALUES (%s, %s, %s, CURDATE())
            """, (ticket_id, customer_email, agent_id))
            cursor.execute(
                'UPDATE customer SET balance = balance - %s WHERE email = %s',
                (charge, customer_email),
            )
        conn.commit()
        return ticket_id
    except Exception:
        conn.rollback()
        raise

#========== Helper function for making bar plot
#Helper function for making pie plot
def make_autopct(values):
    def my_autopct(pct):
        total = sum(values)
        val = int(round(pct*total/100.0))
        # the number and ratio for the pie chart
        return '{p:.2f}%  ({v:d})'.format(p=pct,v=val)
    return my_autopct

#making the pie chart plot
def make_pie(username, index, value):
    plt.figure(figsize=(7,6.5))
    plt.pie(value, labels=index, autopct=make_autopct(value))
    plt.title("Pie: Your Spending in the Last 6 Months")
    plt.legend(loc='upper left')
    output_path = './templates/pic/'+username+'_pie.png'
    plt.savefig(output_path)
    return output_path

#making the bar chart plot
def make_bar(username, index, value):
    plt.figure(figsize=(7,6.5))
    plt.bar(index, height=value)
    plt.title("Bar: Your Spending in the Last 6 Months")
    plt.ylabel("Spending")
    plt.xlabel("Month")
    output_path = './templates/pic/'+username+'_bar.png'
    plt.savefig(output_path)
    return output_path

# ========== initial page that allows general research ==========
@app.route('/')
def index():
    return render_template('index.html')  # Need to define an index.html

# ========== General filght Search ==========
@app.route('/flight_search', methods=['GET', 'POST'])
def flight_search():
    with conn.cursor() as cursor:
        cursor.execute("SELECT DISTINCT arrival_airport FROM flight")
        arrival_airports = cursor.fetchall()
        cursor.execute("SELECT DISTINCT departure_airport FROM flight")
        departure_airports = cursor.fetchall()
        cursor.execute("""
            SELECT DISTINCT airport_city FROM airport
            WHERE airport_name IN (SELECT arrival_airport FROM flight)
        """)
        arrival_cities = cursor.fetchall()
        cursor.execute("""
            SELECT DISTINCT airport_city FROM airport
            WHERE airport_name IN (SELECT departure_airport FROM flight)
        """)
        departure_cities = cursor.fetchall()

        conditions = ["LOWER(status) = 'upcoming'", "departure_time > NOW()"]
        params = []
        error = None
        flight_date = request.form.get('flight_date', '').strip()
        if request.method == 'POST':
            for field, condition in (
                ('departure_city', "departure_airport IN (SELECT airport_name FROM airport WHERE airport_city = %s)"),
                ('departure_airport', "departure_airport = %s"),
                ('arrival_city', "arrival_airport IN (SELECT airport_name FROM airport WHERE airport_city = %s)"),
                ('arrival_airport', "arrival_airport = %s"),
            ):
                value = request.form.get(field, '').strip()
                if value and value != 'all':
                    conditions.append(condition)
                    params.append(value)
            if flight_date:
                try:
                    datetime.strptime(flight_date, '%Y-%m-%d')
                except ValueError:
                    error = 'Please enter a valid travel date.'
                else:
                    conditions.append("DATE(departure_time) = %s")
                    params.append(flight_date)
            if not params and not error:
                error = 'At least one search field should be specified.'

        flights = []
        if not error:
            cursor.execute(
                "SELECT * FROM flight WHERE " + " AND ".join(conditions) + " ORDER BY departure_time",
                params,
            )
            flights = [
                {
                    'flight_number': row[1],
                    'source': row[2],
                    'destination': row[4],
                    'departure_time': row[3],
                    'arrival_time': row[5],
                    'status': row[7],
                    'date': row[3],
                }
                for row in cursor.fetchall()
            ]
    return render_template(
        'flight_search.html', flights=flights, error=error,
        departure_city=departure_cities, departure_airport=departure_airports,
        arrival_city=arrival_cities, arrival_airport=arrival_airports,
        flight_date=flight_date,
    )



# ========== General flight status check  ==========
@app.route('/flight_status', methods=['GET', 'POST'])
def flight_status():
    if request.method == 'POST':
        # 获取表单字段
        flight_number = request.form['flight_number']
        arrival_date = request.form['arrival_date']
        departure_date = request.form['departure_date']
        
        # 检查是否至少填写了一个字段
        if not (flight_number or arrival_date or departure_date):
            error = "At least 1 field should be specified!"
            return render_template('flight_status.html', error=error)
        
        # 设置查询条件
        flag1 = bool(flight_number)
        flag2 = bool(arrival_date)
        flag3 = bool(departure_date)
        
        # Build the WHERE clause from fixed SQL fragments only; every user-supplied
        # value travels as a bound parameter, never as query text.
        conditions = []
        params = []
        if flag1:
            conditions.append("flight_num = %s")
            params.append(flight_number)
        if flag2:
            conditions.append("DATE(arrival_time) = DATE(%s)")
            params.append(arrival_date)
        if flag3:
            conditions.append("DATE(departure_time) = DATE(%s)")
            params.append(departure_date)

        query = (
            "SELECT airline_name, flight_num, departure_time, arrival_time, status "
            "FROM flight WHERE " + " AND ".join(conditions)
        )
        cursor = conn.cursor()
        cursor.execute(query, params)
        status = cursor.fetchall()
        cursor.close()
        
        # 返回查询结果页面
        flight_status = []
        for row in status:
            flight = {
                'airline_name': row[0],
                'flight_number': row[1],
                'departure_time': row[2],
                'arrival_time': row[3],
                'status': row[4]
            }
            flight_status.append(flight)

        # 返回查询结果页面
        return render_template('flight_status.html', flight_status=flight_status)
    
    # 如果是 GET 请求，直接返回表单页面
    return render_template('flight_status.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'GET':
        return render_template('login.html')

    role = request.form.get('identity')
    # Table and column names come only from this fixed mapping.
    accounts = {
        'Customer': ('customer', 'email', 'customer_home'),
        'BookingAgent': ('booking_agent', 'email', 'agent_home'),
        'AirlineStaff': ('airline_staff', 'username', 'staff_home'),
    }
    if role not in accounts:
        return render_template('login.html', error='Please select a valid identity.')

    table, identifier, home = accounts[role]
    username = request.form.get('username' if role == 'AirlineStaff' else 'email', '').strip()
    password = request.form.get('password', '')
    with conn.cursor(pymysql.cursors.DictCursor) as cursor:
        cursor.execute(f"SELECT * FROM {table} WHERE {identifier} = %s", (username,))
        data = cursor.fetchone()
        if not data or not verify_password(password, data['password']):
            return render_template('login.html', error='Invalid credentials')

        permissions = []
        if role == 'AirlineStaff':
            cursor.execute("SELECT permission_type FROM permission WHERE username = %s", (username,))
            permissions = staff_permissions(row['permission_type'] for row in cursor.fetchall())

    # Remove permissions and airline information from any previously logged-in user.
    session.clear()
    session.update(username=username, identity=role, name=data.get('name', username))
    if role == 'AirlineStaff':
        session['airline'] = data['airline_name']
        session['permissions'] = permissions
    return redirect(url_for(home))


# ========== register ==========
@app.route('/register', methods=['GET', 'POST'])
def register():
    with conn.cursor() as cursor:
        cursor.execute("SELECT airline_name FROM airline")
        airline_list = cursor.fetchall()
    identity = request.form.get('identity')
    def registration_form():
        return render_template('register.html', airline_list=airline_list, identity=identity)

    if request.method == 'GET':
        return registration_form()
    try:
        with conn.cursor() as cursor:
            if identity == 'customer':
                fields = ('email', 'name', 'password', 'phone', 'passport_number',
                          'passport_expiry', 'passport_country', 'date_of_birth')
                values = {field: request.form.get(field, '') for field in fields}
                if not all(values.values()):
                    raise ValueError('Please fill in all required fields.')
                datetime.strptime(values['passport_expiry'], '%Y-%m-%d')
                datetime.strptime(values['date_of_birth'], '%Y-%m-%d')
                address = [request.form.get(field, '') or ''
                           for field in ('building_number', 'street', 'city', 'state')]
                cursor.execute("""
                    INSERT INTO customer (
                        email, name, password, building_number, street, city, state,
                        phone_number, passport_number, passport_expiration,
                        passport_country, date_of_birth, balance
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 30000)
                """, (values['email'].strip(), values['name'], hash_password(values['password']),
                      *address, values['phone'], values['passport_number'],
                      values['passport_expiry'], values['passport_country'], values['date_of_birth']))
            elif identity == 'agent':
                email = request.form.get('agent_email', '').strip()
                password = request.form.get('agent_password', '')
                if not email or not password:
                    raise ValueError('Please fill in all required fields.')
                cursor.execute("SELECT COALESCE(MAX(booking_agent_id), 0) FROM booking_agent FOR UPDATE")
                agent_id = cursor.fetchone()[0] + 1
                cursor.execute(
                    "INSERT INTO booking_agent (email, password, booking_agent_id) VALUES (%s, %s, %s)",
                    (email, hash_password(password), agent_id),
                )
            elif identity == 'staff':
                fields = ('username', 'staff_password', 'first_name', 'last_name', 'birthday', 'airline')
                values = {field: request.form.get(field, '') for field in fields}
                if not all(values.values()):
                    raise ValueError('Please fill in all required fields.')
                datetime.strptime(values['birthday'], '%Y-%m-%d')
                cursor.execute("""
                    INSERT INTO airline_staff (
                        username, password, first_name, last_name, date_of_birth, airline_name
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                """, (values['username'].strip(), hash_password(values['staff_password']),
                      values['first_name'], values['last_name'], values['birthday'], values['airline']))
            else:
                raise ValueError('Please select a valid identity.')
        conn.commit()
    except ValueError:
        conn.rollback()
        flash('Please complete all required fields and use valid dates.', 'danger')
        return registration_form()
    except pymysql.IntegrityError:
        conn.rollback()
        flash('This account already exists, or the selected airline is invalid.', 'danger')
        return registration_form()
    except pymysql.MySQLError:
        conn.rollback()
        app.logger.exception('Registration failed')
        flash('Registration could not be completed. Please try again.', 'danger')
        return registration_form()
    flash('Account registered successfully!', 'success')
    return redirect(url_for('login'))


# #####################Customer Begin########################################
#Customer Home page
@app.route('/customer/home', methods=['GET', 'POST'])
def customer_home():
    if 'username' not in session or session.get('identity') != 'Customer':
        return redirect(url_for('login'))

    email = session["username"]
    cursor = conn.cursor()
    
    show_upcoming = request.args.get('show_upcoming', 'I just need the upcoming flight')  # 默认值为 'yes' 表示只显示未来航班
    #only future flight
    if show_upcoming == 'I just need the upcoming flight':
        query = """
            SELECT airline_name, flight_num, departure_airport, departure_time,
                   arrival_airport, arrival_time, price, status, ticket_id, purchase_date
            FROM flight 
            NATURAL JOIN ticket 
            NATURAL JOIN purchases
            WHERE customer_email = %s AND departure_time > NOW()     
            ORDER BY departure_time DESC;
        """
    else:
        # show all flight
        query = """
            SELECT airline_name, flight_num, departure_airport, departure_time,
                   arrival_airport, arrival_time, price, status, ticket_id, purchase_date
            FROM flight 
            NATURAL JOIN ticket 
            NATURAL JOIN purchases
            WHERE customer_email = %s
            ORDER BY departure_time DESC;
        """
    
    cursor.execute(query, (email,))
    purchased_flights = [dict(zip([d[0] for d in cursor.description], row)) for row in cursor.fetchall()]
    cursor.close()

    return render_template('customer_home.html', data=purchased_flights, show_upcoming=show_upcoming)




@app.route('/search_and_purchase', methods=['GET', 'POST'])
@require_role('Customer')
def search_and_purchase():
    email = session['username']
    with conn.cursor() as cursor:
        cursor.execute("SELECT balance FROM customer WHERE email = %s", (email,))
        customer = cursor.fetchone()
    if not customer:
        session.clear()
        return redirect(url_for('login'))

    balance = customer[0]
    flights = []
    error = None
    if request.method == 'POST':
        try:
            action = request.form.get('action')
            if action == 'search':
                flights = search_bookable_flights()
            elif action == 'purchase':
                book_ticket(
                    email, request.form.get('airline_name'), request.form.get('flight_num'),
                    allow_duplicate=request.form.get('confirm') == 'yes',
                )
                flash('Ticket purchased successfully.', 'success')
                return redirect(url_for('search_and_purchase'))
            else:
                error = 'Please select a valid action.'
        except DuplicateBooking as duplicate:
            return render_template(
                'customer_confirm_purchase.html',
                airline_name=request.form.get('airline_name'),
                flight_num=request.form.get('flight_num'), price=duplicate.price,
            )
        except BookingError as exc:
            error = str(exc)
        except pymysql.MySQLError:
            app.logger.exception('Customer purchase/search failed')
            error = 'The request could not be completed. Please try again.'

    return render_template(
        'customer_search_and_purchase.html',
        balance=balance, error=error, search_results=flights,
    )




    
# #Track spending
@app.route('/customer_spending')
@require_role('Customer')
def customer_spending():
    with conn.cursor(pymysql.cursors.DictCursor) as cursor:
        cursor.execute("""
            SELECT p.purchase_date,
                   CASE WHEN t.booking_agent_email IS NULL THEN f.price
                        ELSE ROUND(f.price * 1.1, 2) END AS price
            FROM purchases p
            JOIN ticket t ON p.ticket_id = t.ticket_id
            JOIN flight f ON t.airline_name = f.airline_name AND t.flight_num = f.flight_num
            WHERE p.customer_email = %s AND p.purchase_date <= CURDATE()
            ORDER BY p.purchase_date
        """, (session['username'],))
        spending_data = cursor.fetchall()
    today = datetime.today()
    totals = {}
    for row in spending_data:
        month = row['purchase_date'].year * 100 + row['purchase_date'].month
        totals[month] = totals.get(month, 0) + float(row['price'])
    months = []
    spendings = []
    if spending_data:
        month = spending_data[0]['purchase_date'].replace(day=1)
        while (month.year, month.month) <= (today.year, today.month):
            key = month.year * 100 + month.month
            months.append(key)
            spendings.append(totals.get(key, 0))
            month += relativedelta(months=1)
    return render_template(
        'customer_spending.html', months=months, spendings=spendings,
        now=today.strftime('%Y-%m'), past6m=(today - relativedelta(months=5)).strftime('%Y-%m'),
    )

# ####################Booking Agent Begin########################################

# ####################Booking Agent Begin########################################
# # Booking agent home page
@app.route('/agent/home', methods=['GET', 'POST'])
@require_role('BookingAgent')
def agent_home():
    filters = request.form if request.method == 'POST' else request.args
    query = """
        SELECT f.*, t.ticket_id, p.customer_email
        FROM flight f
        JOIN ticket t ON f.airline_name = t.airline_name AND f.flight_num = t.flight_num
        JOIN purchases p ON t.ticket_id = p.ticket_id
        WHERE t.booking_agent_email = %s
    """
    params = [session['username']]
    if filters.get('show_type', 'upcoming') == 'upcoming':
        query += " AND f.departure_time > NOW()"
    elif filters.get('show_type') == 'delayed':
        query += " AND LOWER(f.status) = 'delayed'"
    for field, condition in (
        ('flight_num', 'f.flight_num = %s'),
        ('departure_city', 'f.departure_airport IN (SELECT airport_name FROM airport WHERE airport_city = %s)'),
        ('arrival_city', 'f.arrival_airport IN (SELECT airport_name FROM airport WHERE airport_city = %s)'),
        ('departure_date', 'DATE(f.departure_time) = %s'),
    ):
        if filters.get(field):
            query += ' AND ' + condition
            params.append(filters[field])
    query += ' ORDER BY f.departure_time'
    with conn.cursor(pymysql.cursors.DictCursor) as cursor:
        cursor.execute(query, params)
        flights = cursor.fetchall()
    return render_template('agent_home.html', flights=flights, username=session['username'])

# # logout
@app.route('/logout', methods=['POST'])
def logout():
    session.clear()  # 清除所有登录信息
    flash("You have been logged out.")
    return redirect(url_for('login'))


# #Purchase and search a ticket for a customer
@app.route('/agent/search_and_purchase', methods=['GET', 'POST'])
@require_role('BookingAgent')
def agent_search_and_purchase():
    flights = []
    if request.method == 'POST':
        try:
            action = request.form.get('action')
            if action == 'search':
                flights = search_bookable_flights(session['username'])
            elif action == 'purchase':
                book_ticket(
                    request.form.get('customer_email'),
                    request.form.get('airline_name'),
                    request.form.get('flight_num'),
                    agent_email=session['username'],
                )
                flash('Ticket successfully purchased for customer.', 'success')
                return redirect(url_for('agent_search_and_purchase'))
            else:
                flash('Please select a valid action.', 'error')
        except BookingError as exc:
            flash(str(exc), 'error')
        except pymysql.MySQLError:
            app.logger.exception('Agent purchase/search failed')
            flash('The request could not be completed. Please try again.', 'error')
    return render_template('agent_search_and_purchase.html', flights=flights)


@app.route('/agent/commission', methods=['GET', 'POST'])
@require_role('BookingAgent')
def agent_commission():
    end_date = datetime.today().date()
    start_date = end_date - timedelta(days=30)
    if request.method == 'POST':
        try:
            selected_start = datetime.strptime(request.form.get('start_date', ''), '%Y-%m-%d').date()
            selected_end = datetime.strptime(request.form.get('end_date', ''), '%Y-%m-%d').date()
            if selected_start > selected_end:
                raise ValueError
        except ValueError:
            flash('Please enter a valid date range.', 'danger')
        else:
            start_date, end_date = selected_start, selected_end

    with conn.cursor(pymysql.cursors.DictCursor) as cursor:
        cursor.execute("""
            SELECT f.price FROM purchases p
            JOIN ticket t ON p.ticket_id = t.ticket_id
            JOIN flight f ON t.flight_num = f.flight_num AND t.airline_name = f.airline_name
            WHERE t.booking_agent_email = %s AND p.purchase_date BETWEEN %s AND %s
        """, (session['username'], start_date, end_date))
        rows = cursor.fetchall()
    total_tickets = len(rows)
    total_commission = sum((Decimal(str(row['price'])) * Decimal('0.1') for row in rows), Decimal('0'))
    average = total_commission / total_tickets if total_tickets else Decimal('0')
    return render_template(
        'agent_commission.html', total_commission=total_commission.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP),
        avg_commission=average.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), total_tickets=total_tickets,
        start_date=start_date, end_date=end_date,
    )


# #Top customers based on number of tickets sold and amount of commission
@app.route('/agent/top_customers')
@require_role('BookingAgent')
def agent_top_customers():
    end = datetime.today().date()
    with conn.cursor(pymysql.cursors.DictCursor) as cursor:
        cursor.execute("""
            SELECT p.customer_email, COUNT(*) AS ticket_count
            FROM purchases p JOIN ticket t ON p.ticket_id = t.ticket_id
            WHERE t.booking_agent_email = %s AND p.purchase_date BETWEEN %s AND %s
            GROUP BY p.customer_email ORDER BY ticket_count DESC, p.customer_email LIMIT 5
        """, (session['username'], end - relativedelta(months=6), end))
        top_ticket_customers = cursor.fetchall()
        cursor.execute("""
            SELECT p.customer_email, SUM(f.price * 0.1) AS total_commission
            FROM purchases p
            JOIN ticket t ON p.ticket_id = t.ticket_id
            JOIN flight f ON t.flight_num = f.flight_num AND t.airline_name = f.airline_name
            WHERE t.booking_agent_email = %s AND p.purchase_date BETWEEN %s AND %s
            GROUP BY p.customer_email ORDER BY total_commission DESC, p.customer_email LIMIT 5
        """, (session['username'], end - relativedelta(years=1), end))
        top_commission_customers = cursor.fetchall()
    return render_template(
        'agent_top_customers.html', top_ticket_customers=top_ticket_customers,
        top_commission_customers=top_commission_customers,
    )

# ###################### Airline Staff Begin##################################
#airline_staff_home
@app.route('/staff_home')  # URL路径
def staff_home():  # 函数名
    # 身份验证 (注意与登录设置保持一致)
    
    if 'username' not in session or session.get('identity') != 'AirlineStaff':
        return redirect(url_for('login'))
    return render_template('staff_home.html') 

# --- Staff permission checks ---
def require_permission(role):
    def wrapper(view):
        @wraps(view)
        def decorated(*args, **kwargs):
            if not session.get('username'):
                return redirect(url_for('login'))
            permissions = session.get('permissions', [])
            if isinstance(permissions, str):
                permissions = [permissions]
            if (session.get('identity') != 'AirlineStaff'
                    or role not in staff_permissions(permissions)):
                return 'Unauthorized', 403
            return view(*args, **kwargs)
        return decorated
    return wrapper

# Flight Management


#view my flight
@app.route('/view_flights')
@require_role('AirlineStaff')
def view_flights():
    if 'username' not in session or session.get('identity') != 'AirlineStaff':
        return redirect(url_for('login'))
    
    airline = session.get('airline')
    time_range = request.args.get('time_range', 'upcoming')
    
    # Base query
    query = """
    SELECT f.*, (
        SELECT COUNT(*) FROM ticket t
        WHERE t.airline_name = f.airline_name AND t.flight_num = f.flight_num
    ) AS passenger_count
    FROM flight f
    WHERE f.airline_name = %s
    """
    params = [airline]
    
    # Time range filter
    if time_range == 'upcoming':
        query += " AND f.departure_time BETWEEN NOW() AND DATE_ADD(NOW(), INTERVAL 30 DAY)"
    elif time_range == 'current':
        query += " AND f.departure_time <= NOW() AND f.arrival_time >= NOW()"
    elif time_range == 'past':
        query += " AND f.arrival_time < NOW()"
    # 'all' shows everything
    
    # Additional filters
    if 'departure_airport' in request.args and request.args['departure_airport']:
        query += " AND f.departure_airport = %s"
        params.append(request.args['departure_airport'])
    
    if 'arrival_airport' in request.args and request.args['arrival_airport']:
        query += " AND f.arrival_airport = %s"
        params.append(request.args['arrival_airport'])
    
    if 'date_from' in request.args and request.args['date_from']:
        query += " AND DATE(f.departure_time) >= %s"
        params.append(request.args['date_from'])
    
    if 'date_to' in request.args and request.args['date_to']:
        query += " AND DATE(f.departure_time) <= %s"
        params.append(request.args['date_to'])
    
    # Group and order
    query += " ORDER BY f.departure_time"
    
    cursor = conn.cursor()
    cursor.execute(query, params)
    flights = [dict(zip([d[0] for d in cursor.description], row)) for row in cursor.fetchall()]
    cursor.close()
    
    return render_template('staff_view_flight.html', 
                         flights=flights,
                         time_range=time_range)


@app.route('/flight_customers')
@require_role('AirlineStaff')
def flight_customers():
    flight_num = request.args.get('flight_num')
    date = request.args.get('date')
    
    query = """
    SELECT c.name, c.email, t.ticket_id, p.purchase_date
    FROM ticket t
    JOIN customer c ON t.customer_email = c.email
    JOIN purchases p ON t.ticket_id = p.ticket_id
    JOIN flight f ON t.flight_num = f.flight_num AND t.airline_name = f.airline_name
    WHERE t.flight_num = %s AND DATE(f.departure_time) = %s
    AND t.airline_name = %s
    """
    
    cursor = conn.cursor()
    cursor.execute(query, (flight_num, date, session.get('airline')))
    customers = cursor.fetchall()
    cursor.close()
    
    # Return as HTML snippet for AJAX loading
    html = ""
    for cust in customers:
        html += f"""
        <tr>
            <td>{escape(cust[0])}</td>
            <td>{escape(cust[1])}</td>
            <td>{cust[2]}</td>
            <td>{cust[3].strftime('%Y-%m-%d')}</td>
        </tr>
        """
    
    return html


#create new flight
@app.route('/create_flight', methods=['GET', 'POST'])
@require_role('AirlineStaff')
@require_permission('Admin')
def create_flight():
    airline = session['airline']
    with conn.cursor(pymysql.cursors.DictCursor) as cursor:
        cursor.execute("SELECT airport_name FROM airport")
        airports = [row['airport_name'] for row in cursor.fetchall()]
        cursor.execute("SELECT airplane_id FROM airplane WHERE airline_name = %s", (airline,))
        airplanes = [row['airplane_id'] for row in cursor.fetchall()]
        if request.method == 'POST':
            try:
                flight_num = int(request.form.get('flight_num', ''))
                price = Decimal(request.form.get('price', ''))
                departure = datetime.fromisoformat(request.form.get('departure_time', ''))
                arrival = datetime.fromisoformat(request.form.get('arrival_time', ''))
                if departure.tzinfo is not None or arrival.tzinfo is not None:
                    raise ValueError('Use local departure and arrival times.')
                if flight_num <= 0 or not price.is_finite() or not Decimal('0') < price <= Decimal('99999999.99'):
                    raise ValueError('Enter a positive flight number and a valid price.')
                dep_airport = request.form.get('departure_airport')
                arr_airport = request.form.get('arrival_airport')
                airplane_id = request.form.get('airplane_id')
                if dep_airport not in airports or arr_airport not in airports:
                    raise ValueError('Please select valid airports.')
                if dep_airport == arr_airport:
                    raise ValueError('Departure and arrival airports must be different.')
                if airplane_id not in airplanes:
                    raise ValueError('Please select an airplane belonging to your airline.')
                if departure <= datetime.now() or departure >= arrival:
                    raise ValueError('Departure must be in the future and earlier than arrival.')
                cursor.execute("""
                    INSERT INTO flight (
                        airline_name, flight_num, departure_airport, arrival_airport,
                        departure_time, arrival_time, price, status, airplane_id
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'upcoming', %s)
                """, (airline, flight_num, dep_airport, arr_airport,
                      departure, arrival, price, airplane_id))
                conn.commit()
                flash('Flight created successfully!', 'success')
                return redirect(url_for('create_flight'))
            except (ValueError, ArithmeticError) as exc:
                flash(str(exc) if isinstance(exc, ValueError) else 'Please enter a valid price.', 'danger')
            except pymysql.MySQLError:
                conn.rollback()
                app.logger.exception('Flight creation failed')
                flash('Could not create this flight. Check whether the flight number already exists.', 'danger')
    return render_template('staff_create_flights.html', airports=airports, airplanes=airplanes)

#change flight status
def is_operator():
    permissions = session.get('permissions', [])
    if isinstance(permissions, str):
        permissions = [permissions]
    return session.get('identity') == 'AirlineStaff' and 'Operator' in staff_permissions(permissions)

@app.route('/change_flight_status')
@require_role('AirlineStaff')
def change_flight_status():
    if not is_operator():
        return "Unauthorized - Operator permission required", 403

    username = session['username']
    cursor = conn.cursor()

    try:
        cursor.execute("SELECT airline_name FROM airline_staff WHERE username = %s", (username,))
        airline = cursor.fetchone()[0]
        session['airline'] = airline  # 用于后续请求

        cursor.execute("SELECT DISTINCT flight_num FROM flight WHERE airline_name = %s", (airline,))
        flight_numbers = cursor.fetchall()

        return render_template('staff_change_status.html', airline=airline, flight_num=flight_numbers)
    except Exception as e:
        app.logger.exception('Loading flight status controls failed')
        return jsonify({'error': 'Database error'}), 500
    finally:
        cursor.close()

@app.route('/get_flight_status')
@require_role('AirlineStaff')
def get_flight_status():
    if not is_operator():
        return jsonify({'error': 'Unauthorized'}), 403

    flight_num = request.args.get('flight_num')
    airline = session.get('airline')

    cursor = conn.cursor()
    try:
        cursor.execute("SELECT status FROM flight WHERE flight_num = %s AND airline_name = %s", (flight_num, airline))
        result = cursor.fetchone()

        if result:
            return jsonify({'status': result[0]})
        else:
            return jsonify({'error': 'Flight not found'}), 404
    except Exception as e:
        app.logger.exception('Reading flight status failed')
        return jsonify({'error': 'Database error'}), 500
    finally:
        cursor.close()

@app.route('/update_flight_status', methods=['POST'])
@require_role('AirlineStaff')
def update_flight_status():
    if not is_operator():
        return jsonify({'error': 'Unauthorized'}), 403

    flight_num = request.form.get('flight_num')
    new_status = request.form.get('new_status', '').strip().lower().replace(' ', '-')
    airline = session.get('airline')

    if not flight_num or not new_status:
        return jsonify({'error': 'Missing required fields'}), 400
    if new_status not in ('upcoming', 'delayed', 'in-progress'):
        return jsonify({'error': 'Invalid flight status'}), 400

    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT flight_num FROM flight WHERE flight_num = %s AND airline_name = %s FOR UPDATE",
            (flight_num, airline),
        )
        if not cursor.fetchone():
            return jsonify({'error': 'Flight not found'}), 404
        cursor.execute(
            "UPDATE flight SET status = %s WHERE flight_num = %s AND airline_name = %s",
            (new_status, flight_num, airline)
        )
        conn.commit()

        return jsonify({'message': f'Flight {flight_num} status updated to {new_status} successfully'})
    except Exception as e:
        conn.rollback()
        app.logger.exception('Updating flight status failed')
        return jsonify({'error': 'Database error updating status'}), 500
    finally:
        cursor.close()




# System Management

#add airplane
# System Management
@app.route('/add_airplane', methods=['GET', 'POST'])
@require_role('AirlineStaff')
@require_permission('Admin')
def add_airplane():
    if request.method == 'POST':
        airplane_id = request.form.get('airplane_id', '').strip()
        step = request.form.get('step')
        try:
            seats = int(request.form.get('seats', ''))
            if not airplane_id or not 0 < seats <= 2147483647 or step not in ('input', 'confirm'):
                raise ValueError
        except ValueError:
            return render_template('staff_add_airplane.html', error='Enter an airplane ID and a positive seat count.')

        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            if step == 'input':
                cursor.execute(
                    "SELECT airplane_id, seats FROM airplane WHERE airline_name = %s",
                    (session['airline'],),
                )
                return render_template(
                    'staff_confirm_airplane.html', airplane_id=airplane_id, seats=seats,
                    airline_name=session['airline'], airplanes_owned=cursor.fetchall(),
                )
            try:
                cursor.execute(
                    "INSERT INTO airplane (airplane_id, seats, airline_name) VALUES (%s, %s, %s)",
                    (airplane_id, seats, session['airline']),
                )
                conn.commit()
            except pymysql.MySQLError:
                conn.rollback()
                app.logger.exception('Adding an airplane failed')
                return render_template('staff_add_airplane.html', error='Could not add this airplane. Check whether the ID already exists.')
        return render_template('staff_add_airplane.html', success=f'Airplane {airplane_id} added successfully!')
    return render_template('staff_add_airplane.html')

#add airport

@app.route('/staff/add_airport', methods=['GET', 'POST'])
@require_role('AirlineStaff')
@require_permission('Admin')
def add_airport():
    if request.method == 'POST':
        airport_name = request.form.get('airport_name', '').strip()
        airport_city = request.form.get('airport_city', '').strip()
        step = request.form.get('step')
        if not airport_name or not airport_city or step not in ('input', 'confirm'):
            return render_template('staff_add_airport.html', error='All fields are required.')
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            if step == 'input':
                airline = session['airline']
                cursor.execute("""
                    SELECT DISTINCT a.airport_name, a.airport_city FROM airport a
                    JOIN flight f ON a.airport_name = f.departure_airport OR a.airport_name = f.arrival_airport
                    WHERE f.airline_name = %s
                """, (airline,))
                return render_template(
                    'staff_confirm_airport.html', airport_name=airport_name, airport_city=airport_city,
                    airline_name=airline, airport_list=cursor.fetchall(),
                )
            try:
                cursor.execute(
                    "INSERT INTO airport (airport_name, airport_city) VALUES (%s, %s)",
                    (airport_name, airport_city),
                )
                conn.commit()
            except pymysql.MySQLError:
                conn.rollback()
                app.logger.exception('Adding an airport failed')
                return render_template('staff_add_airport.html', error='Could not add this airport. Check whether the name already exists.')
        return render_template('staff_add_airport.html', success=f'Airport {airport_name} in {airport_city} added successfully!')
    return render_template('staff_add_airport.html')

#add agent 
@app.route('/staff/add_agent', methods=['GET', 'POST'])
@require_role('AirlineStaff')
@require_permission('Admin')
def add_booking_agent():
    airline = session['airline']
    if request.method == 'POST':
        agent_email = request.form.get('agent_email', '').strip()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT email FROM booking_agent WHERE email = %s", (agent_email,))
                if not cursor.fetchone():
                    flash('This booking agent does not exist.', 'danger')
                else:
                    cursor.execute(
                        "SELECT email FROM booking_agent_work_for WHERE email = %s AND airline_name = %s",
                        (agent_email, airline),
                    )
                    if cursor.fetchone():
                        flash('This agent already works for your airline.', 'danger')
                    else:
                        cursor.execute(
                            "INSERT INTO booking_agent_work_for (email, airline_name) VALUES (%s, %s)",
                            (agent_email, airline),
                        )
                        conn.commit()
                        flash('Booking agent added successfully!', 'success')
        except pymysql.MySQLError:
            conn.rollback()
            app.logger.exception('Adding a booking agent failed')
            flash('Could not add this booking agent. Please try again.', 'danger')
        return redirect(url_for('add_booking_agent'))
    return render_template('staff_add_agent.html')

# Reports & Analytics
@app.route('/view_agents')
@require_role('AirlineStaff')
def view_agents():
    airline = session['airline']
    base_query = """
        SELECT b.email, b.booking_agent_id, {metric}
        FROM purchases p
        JOIN ticket t ON p.ticket_id = t.ticket_id
        JOIN flight f ON t.airline_name = f.airline_name AND t.flight_num = f.flight_num
        JOIN booking_agent b ON t.booking_agent_email = b.email
        WHERE f.airline_name = %s
          AND p.purchase_date BETWEEN %s AND %s
        GROUP BY b.email, b.booking_agent_id
        ORDER BY {metric} DESC, b.email
        LIMIT 5
    """
    end = datetime.today().date()
    with conn.cursor() as cursor:
        cursor.execute(base_query.format(metric='COUNT(*)'), (airline, end - relativedelta(months=1), end))
        top_agents_month = cursor.fetchall()
        cursor.execute(base_query.format(metric='COUNT(*)'), (airline, end - relativedelta(years=1), end))
        top_agents_year = cursor.fetchall()
        cursor.execute(base_query.format(metric='SUM(f.price) * 0.1'), (airline, end - relativedelta(years=1), end))
        top_agents_commission = cursor.fetchall()
    return render_template(
        'staff_view_agent.html', airline=airline,
        top_agents_month=top_agents_month, top_agents_year=top_agents_year,
        top_agents_commission=top_agents_commission,
    )





@app.route('/frequent_customers')
@require_role('AirlineStaff')
def frequent_customers():
    if 'username' not in session or session.get('identity') != 'AirlineStaff':
        return redirect(url_for('login'))

    cursor = conn.cursor(pymysql.cursors.DictCursor)
    try:
        # 获取当前员工所属航空公司
        cursor.execute("SELECT airline_name FROM airline_staff WHERE username = %s", (session['username'],))
        result = cursor.fetchone()
        if not result:
            return "Airline not found for current user", 404
        # airline = result[0]
        airline = result['airline_name']

        selected_email = request.args.get('email')

        # 查询过去一年中乘坐本航空公司航班次数最多的客户
        cursor.execute("""
            SELECT c.email, c.name, c.building_number, c.street, c.city, c.state, 
                   c.phone_number, c.date_of_birth, COUNT(*) as flight_count
            FROM customer c
            JOIN purchases p ON p.customer_email = c.email
            JOIN ticket t ON p.ticket_id = t.ticket_id
            WHERE t.airline_name = %s 
              AND p.purchase_date >= DATE_SUB(NOW(), INTERVAL 1 YEAR)
            GROUP BY c.email, c.name, c.building_number, c.street, c.city, c.state,
                     c.phone_number, c.date_of_birth
            ORDER BY flight_count DESC
            LIMIT 1
        """, (airline,))
        most_freq_customer = cursor.fetchall()

        # 获取所有客户的邮箱和姓名（供下拉菜单使用）
        cursor.execute("""
            SELECT DISTINCT c.email, c.name
            FROM customer c
            JOIN purchases p ON p.customer_email = c.email
            JOIN ticket t ON t.ticket_id = p.ticket_id
            WHERE t.airline_name = %s
        """, (airline,))
        customers = cursor.fetchall()

        history = []
        if selected_email:
            cursor.execute("""
                SELECT f.flight_num, f.departure_airport, f.arrival_airport,
                       f.departure_time, f.arrival_time, f.status, t.ticket_id, f.price
                FROM flight f
                JOIN ticket t ON f.flight_num = t.flight_num AND f.airline_name = t.airline_name
                JOIN purchases p ON p.ticket_id = t.ticket_id
                WHERE p.customer_email = %s AND f.airline_name = %s
                ORDER BY f.departure_time DESC
            """, (selected_email, airline))
            history = cursor.fetchall()


        return render_template('staff_view_frequent_customers.html',
                               airline=airline,
                               most_freq_customer=most_freq_customer,
                               customers=customers,
                               selected_email=selected_email,
                               history=history)

    except Exception as e:
        app.logger.exception('Loading frequent customers failed')
        return jsonify({'error': 'Database error'}), 500
    finally:
        cursor.close()




@app.route('/staff_view_report', methods=['GET', 'POST'])
@require_role('AirlineStaff')
def staff_view_report():
    # 获取职员所属航空公司
    username = session['username']
    airline_query = "SELECT airline_name FROM airline_staff WHERE username=%s"
    cursor = conn.cursor()
    cursor.execute(airline_query, (username,))
    airline = cursor.fetchone()[0]
    
    # 获取日期范围
    today_date = datetime.now().date()
    last_month_date = today_date - relativedelta(days=30)
    last_year_date = today_date - relativedelta(days=365)
    
    # 初始化自定义范围变量
    custom_range_ticket = None
    
    # 处理自定义日期范围表单
    if request.method == 'POST':
        try:
            start_date = datetime.strptime(request.form.get('start_date', ''), '%Y-%m-%d').date()
            end_date = datetime.strptime(request.form.get('end_date', ''), '%Y-%m-%d').date()
            if start_date > end_date:
                raise ValueError
        except ValueError:
            flash('Please enter a valid date range.', 'danger')
            cursor.close()
            return redirect(url_for('staff_view_report'))

        custom_query = """
            SELECT COUNT(*) 
            FROM purchases NATURAL JOIN ticket NATURAL JOIN flight 
            WHERE airline_name=%s 
            AND DATE(purchase_date) BETWEEN %s AND %s
        """
        cursor.execute(custom_query, (airline, start_date, end_date))
        custom_range_ticket = cursor.fetchone()[0] or 0
    
    # 查询票数统计
    last_month_ticket_query = """
        SELECT COUNT(*) 
        FROM purchases NATURAL JOIN ticket NATURAL JOIN flight 
        WHERE airline_name=%s 
        AND DATE(purchase_date) BETWEEN %s AND %s
    """
    cursor.execute(last_month_ticket_query, (airline, last_month_date, today_date))
    last_month_ticket = cursor.fetchone()[0] or 0
    
    last_year_ticket_query = """
        SELECT COUNT(*) 
        FROM purchases NATURAL JOIN ticket NATURAL JOIN flight 
        WHERE airline_name=%s 
        AND DATE(purchase_date) BETWEEN %s AND %s
    """
    cursor.execute(last_year_ticket_query, (airline, last_year_date, today_date))
    last_year_ticket = cursor.fetchone()[0] or 0
    
    # 月度数据查询
    monthly_query = """
        SELECT DATE_FORMAT(purchase_date, '%%Y-%%m') as month, 
               COUNT(*) as count
        FROM purchases NATURAL JOIN ticket NATURAL JOIN flight
        WHERE airline_name=%s
        AND purchase_date >= DATE_SUB(NOW(), INTERVAL 1 YEAR)
        GROUP BY DATE_FORMAT(purchase_date, '%%Y-%%m')
        ORDER BY month
    """
    cursor.execute(monthly_query, (airline,))
    monthly_data_raw = cursor.fetchall()
    cursor.close()
    
    # 处理图表数据
    monthly_data = {}
    monthly_labels = []
    monthly_values = []
    
    # 生成过去12个月的标签
    current_date = datetime.now()
    for i in range(12):
        month_date = current_date - relativedelta(months=i)
        month_str = month_date.strftime('%Y-%m')
        monthly_data[month_str] = 0
        monthly_labels.append(month_str)
    
    # 填充实际数据
    for row in monthly_data_raw:
        monthly_data[row[0]] = row[1]
    
    # 反转顺序(从旧到新)
    monthly_labels.reverse()
    monthly_values = [monthly_data[month] for month in monthly_labels]
    
    return render_template(
        "staff_view_report.html",
        airline=airline,
        today_date=today_date.strftime('%Y-%m-%d'),
        last_month_date=last_month_date.strftime('%Y-%m-%d'),
        last_year_date=last_year_date.strftime('%Y-%m-%d'),
        last_month_ticket=last_month_ticket,
        last_year_ticket=last_year_ticket,
        custom_range_ticket=custom_range_ticket,
        monthly_data=monthly_data,
        monthly_labels=monthly_labels,
        monthly_values=monthly_values
    )

@app.route('/revenue_comparison')
@require_role('AirlineStaff')
def staff_revenue_comparison():
    airline = session['airline']
    today = datetime.today().date()
    last_month = today - timedelta(days=30)
    last_year = today - timedelta(days=365)
    query = """
        SELECT COALESCE(SUM(f.price), 0)
        FROM purchases p
        JOIN ticket t ON p.ticket_id = t.ticket_id
        JOIN flight f ON t.airline_name = f.airline_name AND t.flight_num = f.flight_num
        WHERE f.airline_name = %s AND p.purchase_date BETWEEN %s AND %s
          AND t.booking_agent_email IS {agent_condition} NULL
    """
    values = {}
    with conn.cursor() as cursor:
        for label, start_date in (('last_month', last_month), ('last_year', last_year)):
            for kind, condition in (('non_agent', ''), ('agent', 'NOT')):
                cursor.execute(query.format(agent_condition=condition), (airline, start_date, today))
                values[f'{kind}_{label}'] = float(cursor.fetchone()[0])
    return render_template(
        'staff_revenue_comparison.html', airline=airline, today_date=today,
        last_month_date=last_month, last_year_date=last_year, **values,
    )


# Additional Features
@app.route('/top_destinations')
@require_role('AirlineStaff')
def staff_top_destination():
    username = session['username']
    
    cursor = conn.cursor()
    # Select the airline that staff works for
    query = "SELECT airline_name FROM airline_staff WHERE username = %s"
    cursor.execute(query, (username,))
    airline = cursor.fetchone()
    
    if not airline:
        cursor.close()
        return "Error: Staff not associated with any airline", 400
    
    # Query for top destinations in the past 3 months
    month_query = """
        SELECT f.arrival_airport, a.airport_city, COUNT(p.customer_email) as ticket_count
        FROM purchases p
        JOIN ticket t ON p.ticket_id = t.ticket_id
        JOIN flight f ON t.airline_name = f.airline_name AND t.flight_num = f.flight_num
        JOIN airport a ON a.airport_name = f.arrival_airport
        WHERE f.airline_name = %s 
        AND f.arrival_time BETWEEN DATE_SUB(NOW(), INTERVAL 3 MONTH) AND NOW()
        GROUP BY f.arrival_airport, a.airport_city 
        ORDER BY ticket_count DESC
        LIMIT 3
    """
    cursor.execute(month_query, (airline[0],))
    destination_month = cursor.fetchall()
    
    # Query for top destinations in the past year
    year_query = """
        SELECT f.arrival_airport, a.airport_city, COUNT(p.customer_email) as ticket_count
        FROM purchases p
        JOIN ticket t ON p.ticket_id = t.ticket_id
        JOIN flight f ON t.airline_name = f.airline_name AND t.flight_num = f.flight_num
        JOIN airport a ON a.airport_name = f.arrival_airport
        WHERE f.airline_name = %s 
        AND f.arrival_time BETWEEN DATE_SUB(NOW(), INTERVAL 1 YEAR) AND NOW()
        GROUP BY f.arrival_airport, a.airport_city 
        ORDER BY ticket_count DESC
        LIMIT 3
    """
    cursor.execute(year_query, (airline[0],))
    destination_year = cursor.fetchall()
    
    cursor.close()
    
    return render_template('staff_top_destination.html', 
                         destination_month=destination_month,
                         destination_year=destination_year)


#grand permission
@app.route('/staff/grant_permission', methods=['GET', 'POST'])
@require_role('AirlineStaff')
@require_permission('Admin')
def grant_permission():
    airline = session['airline']
    current_user = session['username']
    if request.method == 'POST':
        target = request.form.get('target_user', '')
        requested = request.form.get('new_permission')
        choices = {
            'Admin': ['Admin'], 'Operator': ['Operator'],
            'Admin and Operator': ['Admin', 'Operator'],
            'AdminOperator': ['Admin', 'Operator'],
        }
        if requested not in choices:
            flash('Please select a valid permission.', 'danger')
            return redirect(url_for('grant_permission'))
        try:
            with conn.cursor(pymysql.cursors.DictCursor) as cursor:
                cursor.execute(
                    "SELECT username FROM airline_staff WHERE username = %s AND airline_name = %s FOR UPDATE",
                    (target, airline),
                )
                if not cursor.fetchone():
                    flash('Staff not found or not in your airline.', 'danger')
                else:
                    cursor.execute("SELECT permission_type FROM permission WHERE username = %s", (target,))
                    existing = staff_permissions(row['permission_type'] for row in cursor.fetchall())
                    granted = []
                    for permission in choices[requested]:
                        if permission not in existing:
                            cursor.execute(
                                "INSERT INTO permission (username, permission_type) VALUES (%s, %s)",
                                (target, permission),
                            )
                            granted.append(permission)
                    conn.commit()
                    if granted:
                        flash(f"Granted {', '.join(granted)} to {target}.", 'success')
                    else:
                        flash('The staff member already has the selected permissions.', 'info')
        except pymysql.MySQLError:
            conn.rollback()
            app.logger.exception('Granting permissions failed')
            flash('Could not grant permissions. Please try again.', 'danger')
        return redirect(url_for('grant_permission'))

    with conn.cursor(pymysql.cursors.DictCursor) as cursor:
        cursor.execute(
            "SELECT username FROM airline_staff WHERE airline_name = %s AND username != %s",
            (airline, current_user),
        )
        staff_list = [row['username'] for row in cursor.fetchall()]
    return render_template('staff_grant_permission.html', staff_list=staff_list)

# ========== 主程序入口 ==========
if __name__ == '__main__':
    # Debug mode exposes the Werkzeug interactive console, so it stays off
    # unless it is explicitly requested for local development.
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
