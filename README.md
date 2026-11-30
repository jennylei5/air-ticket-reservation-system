# Online Air Ticket Reservation System

## Overview

This project is a web application for searching flights, booking tickets, and managing airline operations. It supports three types of registered users: customers, booking agents, and airline staff. Customers book their own flights, agents book on behalf of customers, and staff manage their airline's flights and review business reports.

Built with Python, Flask, and MySQL, the application connects these workflows through a relational database of airlines, airports, airplanes, users, flights, tickets, and purchases. It also includes reports on customer spending, agent commissions, ticket sales, revenue sources, and popular destinations. Ticket purchases use a simulated customer account balance.

Developed by **He (Helen) Tu and Xiangjia Lei** for CSCI-SHU 213 Databases, NYU Shanghai, Spring 2025.

## Features by Role

| Role | Available operations |
| --- | --- |
| Public visitor | Search upcoming flights by departure/arrival city or airport and date; check flight status by flight number and departure/arrival date; register and log in. |
| Customer | Search and purchase tickets; view upcoming flights and booking history; track spending with monthly charts and a custom date range. |
| Booking agent | Search flights offered by affiliated airlines and purchase tickets for customers; view bookings made through the agent; check total commission, average commission per ticket, and ticket counts; view top customers by ticket count and commission. |
| Airline staff | View their airline's flights and passenger lists; manage flights and airline resources according to assigned permissions; review ticket sales, leading booking agents, frequent customers, direct versus agent sales revenue, and top destinations. |

Staff permissions determine which management actions are available:

- **Admin:** create flights, add airplanes and airports, associate existing booking agents with the airline, and grant permissions to other staff in the same airline.
- **Operator:** change flight status.

Staff can hold both permissions. Booking agent commission is calculated as 10% of the flight price.

## Repository Structure

```text
.
|-- app.py                   # Flask routes, database queries, and application logic
|-- templates/               # Jinja2 pages for public searches and role dashboards
|-- tests/                   # Regression tests for booking, permissions, and reports
|-- static/                  # Images and assets used by the web application
|-- images/                  # Project screenshots
|-- sql/
|   |-- 01_schema.sql        # Database tables, primary keys, and foreign keys
|   `-- 02_seed_data.sql     # Sample airlines, users, flights, and purchases
|-- docs/
|   |-- project-brief.pdf    # Course project requirements
|   |-- use-cases.pdf        # Descriptions of user workflows
|   |-- file-description.pdf # Original application file descriptions
|   `-- teamwork-summary.pdf # Team contributions and division of work
|-- .env.example             # Example application and database configuration
|-- requirements.txt         # Python dependencies
|-- LICENSE
`-- README.md
```

## Database Structure

The MySQL database contains **11 tables**. Full column definitions and constraints are in [sql/01_schema.sql](sql/01_schema.sql).

| Table | Purpose |
| --- | --- |
| `airline` | Airline names referenced by airplanes, flights, staff, and agent affiliations. |
| `airport` | Airport names and their cities, used as flight departure and arrival locations. |
| `airplane` | Airplanes belonging to each airline and their seating capacities. |
| `flight` | Flight schedules, routes, prices, statuses, and assigned airplanes. |
| `customer` | Customer accounts, contact and passport information, and simulated balances. |
| `booking_agent` | Booking agent accounts and agent IDs. |
| `booking_agent_work_for` | Affiliations between booking agents and airlines; an agent may represent multiple airlines. |
| `airline_staff` | Staff accounts and the airline each staff member works for. |
| `permission` | Management permissions assigned to airline staff. |
| `ticket` | Individual tickets linked to a flight, a customer, and an optional booking agent. |
| `purchases` | Purchase records linking tickets to customers, with a purchase date and an optional agent ID. |

A flight is identified by the combination of `airline_name` and `flight_num`; an airplane is identified by `airline_name` and `airplane_id`. Tickets reference flights through the composite flight key. Purchase records distinguish direct bookings from agent bookings, providing the data for spending, commission, and sales reports.
