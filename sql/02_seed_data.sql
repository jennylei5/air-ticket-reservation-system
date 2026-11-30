-- =============================================================
-- Online Air Ticket Booking System — sample seed data
--
-- All personal data below is FICTIONAL and exists only to make the
-- application demonstrable.
--
-- Passwords are stored as salted PBKDF2-SHA256 hashes (werkzeug format),
-- never in plaintext. The demo login passwords are:
--
--   demo.customer@example.com  / demo-pass-01   (customer)
--   alice.wang@example.com     / demo-pass-02   (customer)
--   kelsey.wang@example.com    / demo-pass-03   (customer)
--   demo.agent@example.com     / demo-pass-04   (booking agent)
--   staff_operator             / demo-pass-05   (staff, Operator)
--   staff_admin                / demo-pass-06   (staff, Admin)
--   staff_admin_op             / demo-pass-07   (staff, AdminOperator)
--
-- Run with:  mysql -u <user> -p < sql/02_seed_data.sql
-- =============================================================

USE onlineairticketreservationsystem;

-- ------------------------------------------------------------------
-- Airlines
-- ------------------------------------------------------------------
INSERT INTO airline (airline_name) VALUES ('China Eastern');
INSERT INTO airline (airline_name) VALUES ('Air China');

-- ------------------------------------------------------------------
-- Airports
-- ------------------------------------------------------------------
INSERT INTO airport (airport_name, airport_city) VALUES ('JFK', 'NYC');
INSERT INTO airport (airport_name, airport_city) VALUES ('PVG', 'Shanghai');
INSERT INTO airport (airport_name, airport_city) VALUES ('CDG', 'Paris');

-- ------------------------------------------------------------------
-- Airplanes
-- ------------------------------------------------------------------
INSERT INTO airplane (airline_name, airplane_id, seats) VALUES ('China Eastern', 'EX690',  300);
INSERT INTO airplane (airline_name, airplane_id, seats) VALUES ('Air China',     'CA1870', 180);
INSERT INTO airplane (airline_name, airplane_id, seats) VALUES ('China Eastern', 'EX864',  200);

-- ------------------------------------------------------------------
-- Customers (fictional)
-- ------------------------------------------------------------------
INSERT INTO `customer`
    (`email`, `name`, `password`, `building_number`, `street`, `city`,
     `state`, `phone_number`, `passport_number`, `passport_expiration`,
     `passport_country`, `date_of_birth`, `balance`)
VALUES
    ('demo.customer@example.com', 'Demo Customer',
     'pbkdf2:sha256:1000000$V21EQQiZ55TeX1di$ed5ce6bd382e3a521e54f2ec95cbdea5af617e3447311f082e5b65bc03eb4e10',
     '008', 'Sample Street', 'Beijing', 'China',
     '10000000001', 'X00000001', '2034-03-11', 'China', '2000-05-14', 10000.00),

    ('alice.wang@example.com', 'Alice Wang',
     'pbkdf2:sha256:1000000$mcbbn7QTkmcZKn63$880383ed944645aa351ce14d19eb32a848301a03584601d12eabcbd007ca80d3',
     '018', 'Broadway', 'NYC', 'State of New York',
     '2-777-000-0000', 'X00000002', '2028-08-09', 'United States', '1998-12-26', 25670.00),

    ('kelsey.wang@example.com', 'Kelsey Wang',
     'pbkdf2:sha256:1000000$H37hA8lVX8fWzuCD$26881c307c1b48151f86453128dee1257800dc48a494cc10f24ef88d49d780e5',
     '098', 'Sample Avenue', 'Shanghai', 'China',
     '10000000002', 'X00000003', '2034-07-11', 'China', '2001-07-14', 30000.00);

-- ------------------------------------------------------------------
-- Booking agents (fictional)
-- ------------------------------------------------------------------
INSERT INTO booking_agent (email, password, booking_agent_id)
VALUES ('demo.agent@example.com',
        'pbkdf2:sha256:1000000$lRDok5msqlPQwUhA$255fa9b5a110797510324a5bea850c57b93ceaf151de9f867c3477fdbd7c28e8',
        1);

INSERT INTO booking_agent_work_for (email, airline_name)
VALUES ('demo.agent@example.com', 'China Eastern');

-- ------------------------------------------------------------------
-- Airline staff (fictional) and their permissions
-- ------------------------------------------------------------------
INSERT INTO airline_staff
    (airline_name, username, password, first_name, last_name, date_of_birth)
VALUES
    ('China Eastern', 'staff_operator',
     'pbkdf2:sha256:1000000$bEGHdJwiuxaSYNgv$f20bfc08275f833b0a09b5a7997b4cf792746a59899fd39a7c21918a0661531e',
     'Vivian', 'Chen', '1975-03-15'),

    ('China Eastern', 'staff_admin',
     'pbkdf2:sha256:1000000$zbm1GsN1YBvUQMGq$75133c838e97dcd9a75da18ed29f4adc2e265d998820fd647d92610dddfc7fc1',
     'Jenny', 'Ling', '2005-04-19'),

    ('China Eastern', 'staff_admin_op',
     'pbkdf2:sha256:1000000$OE7YYEhVDzj8R7fM$6271c3b896f09421d253aaa118e14992c04de7834fd19aede5df15f1faccfee2',
     'Amelia', 'Chung', '1994-01-01');

INSERT INTO `permission` (`username`, `permission_type`) VALUES
    ('staff_operator', 'Operator'),
    ('staff_admin',    'Admin'),
    ('staff_admin_op', 'AdminOperator');

-- ------------------------------------------------------------------
-- Flights — a mix of statuses so every dashboard view has data
-- ------------------------------------------------------------------
INSERT INTO flight
    (airline_name, flight_num, departure_airport, departure_time,
     arrival_airport, arrival_time, price, status, airplane_id)
VALUES
    ('China Eastern',   1, 'JFK', '2025-04-12 10:00:00', 'CDG', '2025-04-13 14:00:00',  5000.00, 'upcoming',    'EX864'),
    ('China Eastern',   2, 'JFK', '2025-06-12 10:00:00', 'CDG', '2025-06-13 14:00:00', 19900.00, 'upcoming',    'EX864'),
    ('China Eastern',   3, 'JFK', '2025-06-24 10:00:00', 'CDG', '2025-06-25 14:00:00', 20000.00, 'upcoming',    'EX864'),
    ('China Eastern', 463, 'PVG', '2025-05-26 19:00:00', 'JFK', '2025-05-27 20:00:00',  9542.00, 'upcoming',    'EX690'),
    ('China Eastern', 469, 'PVG', '2025-06-10 19:00:00', 'JFK', '2025-06-20 20:00:00',  7900.00, 'upcoming',    'EX690'),
    ('China Eastern', 489, 'PVG', '2026-03-05 19:00:00', 'JFK', '2026-03-09 20:00:00',  9542.00, 'delayed',     'EX690'),
    ('Air China',     123, 'PVG', '2025-05-01 19:00:00', 'JFK', '2025-05-02 20:00:00', 10329.00, 'in-progress', 'CA1870');

-- ------------------------------------------------------------------
-- Tickets and purchases
-- ------------------------------------------------------------------
-- Booked through an agent
INSERT INTO `ticket`
    (`ticket_id`, `flight_num`, `airline_name`, `customer_email`, `booking_agent_email`)
VALUES (101, 1, 'China Eastern', 'demo.customer@example.com', 'demo.agent@example.com');

INSERT INTO purchases (ticket_id, customer_email, booking_agent_id, purchase_date)
VALUES (101, 'demo.customer@example.com', 1, '2024-12-12');

-- Booked directly by the customer, with no agent involved
INSERT INTO `ticket`
    (`ticket_id`, `flight_num`, `airline_name`, `customer_email`, `booking_agent_email`)
VALUES (105, 123, 'Air China', 'alice.wang@example.com', NULL);

INSERT INTO purchases (ticket_id, customer_email, booking_agent_id, purchase_date)
VALUES (105, 'alice.wang@example.com', NULL, '2025-02-04');
