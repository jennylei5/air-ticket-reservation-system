"""Regression checks: run with `py -m unittest discover -s tests -v`.

SQLite executes the application's queries against the project schema, with a
small adapter for MySQL syntax. These tests do not verify MySQL row locking.
"""

import re
import sqlite3
import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

import pymysql

import app as application


sqlite3.register_adapter(Decimal, str)
sqlite3.register_adapter(date, lambda value: value.isoformat())
sqlite3.register_adapter(datetime, lambda value: value.isoformat(' '))
sqlite3.register_converter('DATE', lambda value: date.fromisoformat(value.decode()))
sqlite3.register_converter('DATETIME', lambda value: datetime.fromisoformat(value.decode()))


class Cursor:
    def __init__(self, database, dictionary=False):
        self.database = database
        self.raw = database.raw.cursor()
        self.dictionary = dictionary

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def execute(self, query, params=()):
        self.database.queries.append((query, params))
        if self.database.fail_on and self.database.fail_on in query:
            raise pymysql.OperationalError('Simulated database failure')
        query = re.sub(r'\bFOR UPDATE\b', '', query, flags=re.I)
        query = query.replace('%%', '%')
        query = re.sub(
            r'DATE_(SUB|ADD)\(NOW\(\), INTERVAL (\d+) (MONTH|YEAR|DAY)\)',
            lambda m: "datetime('now', '{}{} {}')".format(
                '-' if m[1] == 'SUB' else '+', m[2], m[3].lower()), query,
        )
        query = re.sub(r"DATE_FORMAT\((\w+), '(%Y-%m)'\)", r"strftime('\2', \1)", query)
        query = query.replace('GREATEST(', 'MAX(').replace('%s', '?')
        try:
            self.raw.execute(query, params)
        except sqlite3.IntegrityError as exc:
            raise pymysql.IntegrityError(str(exc)) from exc
        except sqlite3.Error as exc:
            raise pymysql.OperationalError(str(exc)) from exc
        return self.raw.rowcount

    @property
    def description(self):
        return self.raw.description

    @property
    def lastrowid(self):
        return self.raw.lastrowid

    def convert(self, row):
        if row is not None and self.dictionary:
            return dict(zip([column[0] for column in self.description], row))
        return row

    def fetchone(self):
        return self.convert(self.raw.fetchone())

    def fetchall(self):
        return [self.convert(row) for row in self.raw.fetchall()]

    def close(self):
        self.raw.close()


class Database:
    def __init__(self):
        self.raw = sqlite3.connect(':memory:', detect_types=sqlite3.PARSE_DECLTYPES)
        self.raw.execute('PRAGMA foreign_keys = ON')
        self.raw.create_function('NOW', 0, lambda: datetime.now().isoformat(' '))
        self.raw.create_function('CURDATE', 0, lambda: date.today().isoformat())
        self.queries = []
        self.fail_on = None
        self.commits = 0
        self.rollbacks = 0
        schema = (Path(application.__file__).parent / 'sql/01_schema.sql').read_text(encoding='utf-8')
        for table, definition in re.findall(r'CREATE TABLE `([^`]+)` \((.*?)\) ENGINE', schema, re.S):
            if table == 'ticket':
                definition = re.sub(
                    r'`ticket_id`\s+int\(11\)\s+NOT NULL AUTO_INCREMENT',
                    '`ticket_id` INTEGER PRIMARY KEY AUTOINCREMENT', definition,
                )
                definition = definition.replace('PRIMARY KEY (`ticket_id`),', '')
            self.raw.execute(f'CREATE TABLE `{table}` ({definition})')

    def cursor(self, cursorclass=None):
        return Cursor(self, cursorclass is pymysql.cursors.DictCursor)

    def begin(self):
        self.raw.execute('BEGIN')

    def commit(self):
        self.commits += 1
        self.raw.commit()

    def rollback(self):
        self.rollbacks += 1
        self.raw.rollback()

    def close(self):
        self.raw.close()


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = application.hash_password('test-password')

    def setUp(self):
        application.app.config.update(TESTING=True, SECRET_KEY='test-only')
        self.db = Database()
        self.addCleanup(self.db.close)
        self.addCleanup(patch.stopall)
        patch.object(application, 'conn', self.db).start()
        self.client = application.app.test_client()
        self.departure = datetime.now().replace(microsecond=0) + timedelta(days=5)
        self.arrival = self.departure + timedelta(hours=2)
        self.sql("INSERT INTO airline VALUES ('A'), ('B')")
        self.sql("INSERT INTO airport VALUES ('PVG', 'Shanghai'), ('JFK', 'New York')")
        self.sql("INSERT INTO airplane VALUES ('A', 'plane-1', 2), ('B', 'plane-1', 5)")
        for airline in ('A', 'B'):
            self.sql("INSERT INTO flight VALUES (?, 1, 'PVG', ?, 'JFK', ?, 100.25, 'upcoming', 'plane-1')",
                     (airline, self.departure, self.arrival))
        self.sql("""INSERT INTO customer VALUES (
            'customer@example.com', 'Customer', ?, '', '', '', '', '123', 'P123',
            '2035-01-01', 'China', '2000-01-01', 1000
        )""", (self.password,))
        self.sql("INSERT INTO booking_agent VALUES ('agent@example.com', ?, 1)", (self.password,))
        self.sql("INSERT INTO booking_agent_work_for VALUES ('agent@example.com', 'A')")
        for username, airline in (('admin', 'A'), ('plain_staff', 'A'), ('other_staff', 'B')):
            self.sql("INSERT INTO airline_staff VALUES (?, ?, 'First', 'Last', '2000-01-01', ?)",
                     (username, self.password, airline))
        self.sql("INSERT INTO permission VALUES ('admin', 'Admin'), ('admin', 'Operator')")
        self.db.raw.commit()
        self.customer()

    def sql(self, query, params=()):
        return self.db.raw.execute(query, params)

    def identity(self, role, username, **extra):
        with self.client.session_transaction() as session:
            session.clear()
            session.update(identity=role, username=username, name=username, **extra)

    def customer(self):
        self.identity('Customer', 'customer@example.com')

    def agent(self):
        self.identity('BookingAgent', 'agent@example.com')

    def staff(self, permissions=None):
        self.identity('AirlineStaff', 'admin', airline='A',
                      permissions=['Admin', 'Operator'] if permissions is None else permissions)

    def purchase(self, airline='A', **extra):
        return self.client.post('/search_and_purchase', data={
            'action': 'purchase', 'airline_name': airline, 'flight_num': '1', **extra,
        })

    def agent_purchase(self, airline='A'):
        return self.client.post('/agent/search_and_purchase', data={
            'action': 'purchase', 'airline_name': airline, 'flight_num': '1',
            'customer_email': 'customer@example.com',
        })

    def counts(self):
        return tuple(self.sql(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                     for table in ('ticket', 'purchases'))

    def add_booking(self, airline='A', agent=None, when=None):
        ticket = self.sql("""INSERT INTO ticket (airline_name, flight_num, customer_email, booking_agent_email)
            VALUES (?, 1, 'customer@example.com', ?)""", (airline, agent)).lastrowid
        self.sql("INSERT INTO purchases VALUES (?, 'customer@example.com', ?, ?)",
                 (ticket, 1 if agent else None, when or date.today()))
        self.db.raw.commit()
        return ticket

    def test_customer_purchase_creates_one_ticket_and_purchase_and_deducts_balance(self):
        response = self.purchase()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.counts(), (1, 1))
        self.assertAlmostEqual(self.sql('SELECT balance FROM customer').fetchone()[0], 899.75)
        self.assertIsNone(self.sql('SELECT booking_agent_id FROM purchases').fetchone()[0])
        self.assertEqual(self.db.commits, 1)

    def test_purchase_failure_rolls_back_ticket_and_balance(self):
        self.db.fail_on = 'INSERT INTO purchases'
        with self.assertLogs(application.app.logger, level='ERROR'):
            response = self.purchase()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.counts(), (0, 0))
        self.assertEqual(self.sql('SELECT balance FROM customer').fetchone()[0], 1000)
        self.assertEqual(self.db.commits, 0)
        self.assertGreater(self.db.rollbacks, 0)

    def test_insufficient_balance_does_not_create_ticket(self):
        self.sql('UPDATE customer SET balance = 1')
        self.db.raw.commit()
        response = self.purchase()
        self.assertIn(b'Insufficient balance', response.data)
        self.assertEqual(self.counts(), (0, 0))

    def test_sold_out_flight_does_not_deduct_balance(self):
        self.sql('UPDATE airplane SET seats = 1 WHERE airline_name = ?', ('A',))
        self.add_booking()
        response = self.purchase()
        self.assertIn(b'No available seats', response.data)
        self.assertEqual(self.counts(), (1, 1))
        self.assertEqual(self.sql('SELECT balance FROM customer').fetchone()[0], 1000)

    def test_duplicate_purchase_requires_confirmation(self):
        self.add_booking()
        response = self.purchase()
        self.assertIn(b'You already bought this flight', response.data)
        self.assertEqual(self.counts(), (1, 1))
        self.assertEqual(self.purchase(confirm='yes').status_code, 302)
        self.assertEqual(self.counts(), (2, 2))

    def test_same_flight_number_at_other_airline_is_not_duplicate_or_sold_seat(self):
        self.add_booking(airline='B')
        self.assertEqual(self.purchase().status_code, 302)
        self.assertEqual(self.counts(), (2, 2))

    def test_agent_purchase_records_agent_and_commission_charge(self):
        self.agent()
        self.assertEqual(self.agent_purchase().status_code, 302)
        self.assertEqual(self.counts(), (1, 1))
        self.assertEqual(self.sql('SELECT booking_agent_email FROM ticket').fetchone()[0], 'agent@example.com')
        self.assertEqual(self.sql('SELECT booking_agent_id FROM purchases').fetchone()[0], 1)
        self.assertAlmostEqual(self.sql('SELECT balance FROM customer').fetchone()[0], 889.72)

    def test_agent_cannot_purchase_for_unaffiliated_airline(self):
        self.agent()
        response = self.agent_purchase('B')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'not authorized', response.data)
        self.assertEqual(self.counts(), (0, 0))

    def test_agent_duplicate_booking_is_rejected(self):
        self.add_booking()
        self.agent()
        self.assertIn(b'already has a ticket', self.agent_purchase().data)
        self.assertEqual(self.counts(), (1, 1))

    def test_direct_posts_cannot_book_departed_delayed_or_nonexistent_flights(self):
        for mutation, message in (
            ("UPDATE flight SET departure_time = '2020-01-01 00:00:00'", b'no longer available'),
            ("UPDATE flight SET status = 'delayed'", b'no longer available'),
            ("DELETE FROM flight", b'Flight not found'),
        ):
            with self.subTest(mutation=mutation):
                self.sql(mutation)
                self.db.raw.commit()
                self.assertIn(message, self.purchase().data)
                self.assertEqual(self.counts(), (0, 0))

    def test_anonymous_and_wrong_role_cannot_use_customer_purchase(self):
        with self.client.session_transaction() as session:
            session.clear()
        self.assertEqual(self.purchase().status_code, 302)
        self.agent()
        self.assertEqual(self.purchase().status_code, 403)
        self.assertEqual(self.counts(), (0, 0))

    def test_staff_routes_reject_other_roles_even_with_staff_session_fields(self):
        self.identity('Customer', 'customer@example.com', permissions=['Admin', 'Operator'], airline='A')
        for path in ('/view_flights', '/flight_customers', '/create_flight', '/change_flight_status',
                     '/get_flight_status', '/add_airplane', '/staff/add_airport', '/staff/add_agent',
                     '/view_agents', '/frequent_customers', '/staff_view_report',
                     '/revenue_comparison', '/top_destinations', '/staff/grant_permission'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)

    def test_staff_login_loads_all_permission_rows(self):
        response = self.client.post('/login', data={
            'identity': 'AirlineStaff', 'username': 'admin', 'password': 'test-password',
        })
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as session:
            self.assertEqual(session['permissions'], ['Admin', 'Operator'])

    def test_staff_without_permission_can_log_in(self):
        response = self.client.post('/login', data={
            'identity': 'AirlineStaff', 'username': 'plain_staff', 'password': 'test-password',
        })
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as session:
            self.assertEqual(session['permissions'], [])

    def test_legacy_combined_permission_and_switching_roles(self):
        self.sql("DELETE FROM permission WHERE username = 'admin'")
        self.sql("INSERT INTO permission VALUES ('admin', 'AdminOperator')")
        self.db.raw.commit()
        self.client.post('/login', data={
            'identity': 'AirlineStaff', 'username': 'admin', 'password': 'test-password',
        })
        with self.client.session_transaction() as session:
            self.assertEqual(session['permissions'], ['Admin', 'Operator'])
        self.client.post('/login', data={
            'identity': 'Customer', 'email': 'customer@example.com', 'password': 'test-password',
        })
        with self.client.session_transaction() as session:
            self.assertNotIn('permissions', session)
            self.assertNotIn('airline', session)

    def test_search_capacity_and_customer_page_use_composite_keys(self):
        self.add_booking('B')
        response = self.client.post('/search_and_purchase', data={'action': 'search'})
        self.assertEqual(response.status_code, 200)
        with application.app.test_request_context(method='POST'):
            flights = application.search_bookable_flights()
        self.assertEqual({f['airline_name']: f['remaining_seats'] for f in flights}, {'A': 2, 'B': 4})
        self.assertIn(b'100.25', response.data)
        self.assertIn(b'Buy</button>', response.data)

    def test_agent_search_only_returns_affiliated_airlines(self):
        self.agent()
        with application.app.test_request_context(method='POST'):
            flights = application.search_bookable_flights('agent@example.com')
        self.assertEqual([flight['airline_name'] for flight in flights], ['A'])

    def test_public_search_displays_status_and_parameterizes_user_input(self):
        response = self.client.get('/flight_search')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'upcoming', response.data)
        injection = 'PVG" OR 1=1 --'
        response = self.client.post('/flight_search', data={'departure_airport': injection})
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'No upcoming flights', response.data)
        query, params = self.db.queries[-1]
        self.assertNotIn(injection, query)
        self.assertIn(injection, params)
        self.assertIn(b'<option value="PVG">PVG</option>', response.data)

    def test_empty_public_search_preserves_dropdown_options_and_shows_error(self):
        response = self.client.post('/flight_search', data={})
        self.assertIn(b'At least one search field', response.data)
        self.assertIn(b'<option value="Shanghai">Shanghai</option>', response.data)

    def test_agent_home_get_lists_bookings_without_cross_airline_duplicates(self):
        self.add_booking(agent='agent@example.com')
        self.agent()
        response = self.client.get('/agent/home')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data.count(b'<td>customer@example.com</td>'), 1)

    def test_commission_default_date_filter_and_custom_range(self):
        self.add_booking(agent='agent@example.com')
        self.add_booking(agent='agent@example.com', when=date.today() - timedelta(days=60))
        self.agent()
        response = self.client.get('/agent/commission')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'10.03', response.data)
        response = self.client.post('/agent/commission', data={
            'start_date': (date.today() - timedelta(days=90)).isoformat(),
            'end_date': date.today().isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'20.05', response.data)

    def test_spending_includes_agent_fee_and_defaults_to_six_months(self):
        self.add_booking(agent='agent@example.com')
        with patch.object(application, 'render_template', return_value='ok') as render:
            self.assertEqual(self.client.get('/customer_spending').status_code, 200)
        context = render.call_args.kwargs
        self.assertAlmostEqual(context['spendings'][-1], 110.28)
        self.assertEqual(context['past6m'], (datetime.today() - application.relativedelta(months=5)).strftime('%Y-%m'))

    def test_agent_top_customers_and_staff_reports_render(self):
        self.add_booking(agent='agent@example.com')
        self.agent()
        self.assertEqual(self.client.get('/agent/top_customers').status_code, 200)
        self.staff()
        for path in ('/view_agents', '/frequent_customers', '/staff_view_report', '/revenue_comparison',
                     '/top_destinations', '/view_flights', '/create_flight', '/staff/add_agent',
                     '/staff/grant_permission', '/change_flight_status'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_staff_agent_rankings_only_count_own_airline_sales(self):
        self.add_booking(agent='agent@example.com')
        self.add_booking('B', agent='agent@example.com')
        self.staff()
        with patch.object(application, 'render_template', return_value='ok') as render:
            self.client.get('/view_agents')
        self.assertEqual(render.call_args.kwargs['top_agents_month'][0][2], 1)

    def test_report_form_correct_endpoint_and_zero_results_visible(self):
        self.staff()
        response = self.client.post('/staff_view_report', data={
            'start_date': date.today().isoformat(), 'end_date': date.today().isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'action="/staff_view_report"', response.data)
        self.assertIn(b'Total tickets: 0', response.data)

    def test_reversed_report_range_is_rejected(self):
        self.staff()
        response = self.client.post('/staff_view_report', data={
            'start_date': '2030-01-01', 'end_date': '2020-01-01',
        })
        self.assertEqual(response.status_code, 302)

    def test_revenue_keeps_cents(self):
        self.add_booking()
        self.staff()
        with patch.object(application, 'render_template', return_value='ok') as render:
            self.client.get('/revenue_comparison')
        self.assertEqual(render.call_args.kwargs['non_agent_last_month'], 100.25)

    def test_operator_denial_is_403_instead_of_missing_template(self):
        self.staff(['Admin'])
        self.assertEqual(self.client.get('/change_flight_status').status_code, 403)

    def test_status_validation_normalization_and_unknown_flight(self):
        self.staff()
        response = self.client.post('/update_flight_status', data={'flight_num': '1', 'new_status': 'unknown'})
        self.assertEqual(response.status_code, 400)
        response = self.client.post('/update_flight_status', data={'flight_num': '999', 'new_status': 'Delayed'})
        self.assertEqual(response.status_code, 404)
        response = self.client.post('/update_flight_status', data={'flight_num': '1', 'new_status': 'In Progress'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.sql("SELECT status FROM flight WHERE airline_name = 'A'").fetchone()[0], 'in-progress')
        self.assertEqual(self.sql("SELECT status FROM flight WHERE airline_name = 'B'").fetchone()[0], 'upcoming')

    def test_negative_airplane_seats_rejected_even_on_confirmation(self):
        self.staff()
        response = self.client.post('/add_airplane', data={
            'step': 'confirm', 'airplane_id': 'bad-plane', 'seats': '-1',
        })
        self.assertIn(b'positive seat count', response.data)
        self.assertEqual(self.sql('SELECT COUNT(*) FROM airplane').fetchone()[0], 2)

    def test_airport_confirmation_uses_staff_airline(self):
        self.staff()
        response = self.client.post('/staff/add_airport', data={
            'step': 'input', 'airport_name': 'LHR', 'airport_city': 'London',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Airports Used by A', response.data)

    def test_permission_grants_reject_invalid_values_and_other_airlines(self):
        self.staff()
        for permission, target in (('anything', 'plain_staff'), ('Admin', 'other_staff')):
            with self.subTest(permission=permission, target=target):
                response = self.client.post('/staff/grant_permission', data={
                    'target_user': target, 'new_permission': permission,
                })
                self.assertEqual(response.status_code, 302)
        self.assertEqual(self.sql('SELECT COUNT(*) FROM permission').fetchone()[0], 2)

    def test_permission_grants_preserve_both_roles_and_do_not_duplicate(self):
        self.staff()
        for permission in ('Admin', 'Operator', 'Admin'):
            self.client.post('/staff/grant_permission', data={
                'target_user': 'plain_staff', 'new_permission': permission,
            })
        permissions = self.sql("SELECT permission_type FROM permission WHERE username = 'plain_staff'").fetchall()
        self.assertEqual(sorted(row[0] for row in permissions), ['Admin', 'Operator'])

    def test_customer_registration_optional_addresses_and_invalid_staff_dates(self):
        response = self.client.post('/register', data={
            'identity': 'customer', 'email': 'new@example.com', 'name': 'New',
            'password': 'test', 'phone': '123', 'passport_number': 'P2',
            'passport_expiry': '2035-01-01', 'passport_country': 'China', 'date_of_birth': '2000-01-01',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.sql("SELECT street FROM customer WHERE email = 'new@example.com'").fetchone()[0], '')
        response = self.client.post('/register', data={
            'identity': 'staff', 'username': 'new_staff', 'staff_password': 'test',
            'first_name': 'New', 'last_name': 'Staff', 'birthday': 'bad-date', 'airline': 'A',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<option value="A">A</option>', response.data)

    def test_passenger_names_are_escaped(self):
        self.sql("UPDATE customer SET name = '<script>alert(1)</script>'")
        self.add_booking()
        self.staff()
        response = self.client.get('/flight_customers', query_string={
            'flight_num': '1', 'date': self.departure.date().isoformat(),
        })
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'<script>', response.data)
        self.assertIn(b'&lt;script&gt;', response.data)

    def test_connection_is_lazy_scoped_to_request_and_closed(self):
        connections = []
        def connect(**kwargs):
            database = Mock()
            cursor = Mock()
            cursor.__enter__ = Mock(return_value=cursor)
            cursor.__exit__ = Mock(return_value=False)
            cursor.fetchall.return_value = []
            database.cursor.return_value = cursor
            connections.append(database)
            return database
        patch.object(application, 'conn', application.LocalProxy(application.request_db_connection)).start()
        with patch.object(application.pymysql, 'connect', side_effect=connect):
            self.client.get('/')
            self.assertEqual(connections, [])
            self.client.get('/flight_search')
            self.client.get('/flight_search')
        self.assertEqual(len(connections), 2)
        for database in connections:
            database.rollback.assert_called_once()
            database.close.assert_called_once()

    def test_creating_flight_validates_input_and_airline_ownership(self):
        self.staff()
        self.sql("INSERT INTO airplane VALUES ('B', 'foreign-plane', 10)")
        self.db.raw.commit()
        data = {
            'flight_num': '2', 'departure_airport': 'PVG', 'arrival_airport': 'JFK',
            'departure_time': self.departure.isoformat(), 'arrival_time': self.arrival.isoformat(),
            'price': '123.45', 'airplane_id': 'plane-1',
        }
        for invalid in ({'price': '-1'}, {'price': 'NaN'}, {'flight_num': 'bad'},
                        {'arrival_airport': 'PVG'}, {'airplane_id': 'foreign-plane'},
                        {'arrival_time': (self.departure - timedelta(hours=1)).isoformat()}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.client.post('/create_flight', data={**data, **invalid}).status_code, 200)
                self.assertEqual(self.sql('SELECT COUNT(*) FROM flight').fetchone()[0], 2)
        self.assertEqual(self.client.post('/create_flight', data=data).status_code, 302)
        self.assertEqual(self.sql("SELECT status FROM flight WHERE airline_name = 'A' AND flight_num = 2").fetchone()[0], 'upcoming')

    def test_add_airplane_airport_and_agent_affiliation(self):
        self.staff()
        response = self.client.post('/add_airplane', data={
            'step': 'confirm', 'airplane_id': 'new-plane', 'seats': '10',
        })
        self.assertIn(b'added successfully', response.data)
        self.assertEqual(self.sql("SELECT airline_name FROM airplane WHERE airplane_id = 'new-plane'").fetchone()[0], 'A')
        response = self.client.post('/staff/add_airport', data={
            'step': 'confirm', 'airport_name': 'LHR', 'airport_city': 'London',
        })
        self.assertIn(b'added successfully', response.data)
        self.sql("INSERT INTO booking_agent VALUES ('new-agent@example.com', ?, 2)", (self.password,))
        self.db.raw.commit()
        self.assertEqual(self.client.post('/staff/add_agent', data={'agent_email': 'new-agent@example.com'}).status_code, 302)
        self.assertEqual(self.sql("SELECT airline_name FROM booking_agent_work_for WHERE email = 'new-agent@example.com'").fetchone()[0], 'A')

    def test_agent_and_staff_registration_and_duplicate_account(self):
        response = self.client.post('/register', data={
            'identity': 'agent', 'agent_email': 'new-agent@example.com', 'agent_password': 'test',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.sql("SELECT booking_agent_id FROM booking_agent WHERE email = 'new-agent@example.com'").fetchone()[0], 2)
        data = {'identity': 'staff', 'username': 'new_staff', 'staff_password': 'test',
                'first_name': 'New', 'last_name': 'Staff', 'birthday': '2000-01-01', 'airline': 'A'}
        self.assertEqual(self.client.post('/register', data=data).status_code, 302)
        self.assertIn(b'already exists', self.client.post('/register', data=data).data)

    def test_public_status_lookup_and_failed_login(self):
        response = self.client.post('/flight_status', data={
            'flight_number': '1', 'arrival_date': '', 'departure_date': '',
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'upcoming', response.data)
        response = self.client.post('/login', data={
            'identity': 'Customer', 'email': 'customer@example.com', 'password': '',
        })
        self.assertIn(b'Invalid credentials', response.data)


if __name__ == '__main__':
    unittest.main()
