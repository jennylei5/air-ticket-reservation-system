-- =============================================================
-- Online Air Ticket Booking System — schema
--
-- Consolidated from the original Part 2 create-tables script plus the
-- follow-up ALTER statements, so the whole schema now builds in one pass.
-- Tables are dropped in reverse dependency order to make reruns idempotent.
--
-- Run with:  mysql -u <user> -p < sql/01_schema.sql
-- =============================================================

CREATE DATABASE IF NOT EXISTS onlineairticketreservationsystem
    DEFAULT CHARACTER SET utf8mb4
    DEFAULT COLLATE utf8mb4_unicode_ci;

USE onlineairticketreservationsystem;

DROP TABLE IF EXISTS `purchases`;
DROP TABLE IF EXISTS `ticket`;
DROP TABLE IF EXISTS `flight`;
DROP TABLE IF EXISTS `booking_agent_work_for`;
DROP TABLE IF EXISTS `booking_agent`;
DROP TABLE IF EXISTS `customer`;
DROP TABLE IF EXISTS `permission`;
DROP TABLE IF EXISTS `airline_staff`;
DROP TABLE IF EXISTS `airplane`;
DROP TABLE IF EXISTS `airport`;
DROP TABLE IF EXISTS `airline`;

-- -------------------------------------------------------------
-- Reference tables
-- -------------------------------------------------------------
CREATE TABLE `airline` (
  `airline_name` varchar(50) NOT NULL,
  PRIMARY KEY (`airline_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `airport` (
  `airport_name` varchar(50) NOT NULL,
  `airport_city` varchar(50) NOT NULL,
  PRIMARY KEY (`airport_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `airplane` (
  `airline_name` varchar(50) NOT NULL,
  `airplane_id`  varchar(50) NOT NULL,
  `seats`        int(11)     NOT NULL,
  PRIMARY KEY (`airline_name`, `airplane_id`),
  FOREIGN KEY (`airline_name`) REFERENCES `airline`(`airline_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- -------------------------------------------------------------
-- Users: airline staff, booking agents, customers
--
-- `password` is 255 chars to hold a salted hash, not a raw password.
-- -------------------------------------------------------------
CREATE TABLE `airline_staff` (
  `username`      varchar(50)  NOT NULL,
  `password`      varchar(255) NOT NULL,
  `first_name`    varchar(50)  NOT NULL,
  `last_name`     varchar(50)  NOT NULL,
  `date_of_birth` date         NOT NULL,
  `airline_name`  varchar(50)  NOT NULL,
  PRIMARY KEY (`username`),
  FOREIGN KEY (`airline_name`) REFERENCES `airline`(`airline_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `permission` (
  `username`        varchar(50) NOT NULL,
  `permission_type` varchar(50) NOT NULL,
  PRIMARY KEY (`username`, `permission_type`),
  FOREIGN KEY (`username`) REFERENCES `airline_staff`(`username`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `booking_agent` (
  `email`            varchar(50)  NOT NULL,
  `password`         varchar(255) NOT NULL,
  `booking_agent_id` int(11)      NOT NULL,
  PRIMARY KEY (`email`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `booking_agent_work_for` (
  `email`        varchar(50) NOT NULL,
  `airline_name` varchar(50) NOT NULL,
  PRIMARY KEY (`email`, `airline_name`),
  FOREIGN KEY (`email`)        REFERENCES `booking_agent`(`email`),
  FOREIGN KEY (`airline_name`) REFERENCES `airline`(`airline_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- `phone_number` is varchar, not int: international numbers contain separators
-- and an 11-digit number overflows INT. `balance` was added by a later ALTER.
CREATE TABLE `customer` (
  `email`               varchar(50)  NOT NULL,
  `name`                varchar(50)  NOT NULL,
  `password`            varchar(255) NOT NULL,
  `building_number`     varchar(30)  NOT NULL,
  `street`              varchar(30)  NOT NULL,
  `city`                varchar(30)  NOT NULL,
  `state`               varchar(30)  NOT NULL,
  `phone_number`        varchar(20)  NOT NULL,
  `passport_number`     varchar(30)  NOT NULL,
  `passport_expiration` date         NOT NULL,
  `passport_country`    varchar(50)  NOT NULL,
  `date_of_birth`       date         NOT NULL,
  `balance`             decimal(10,2) DEFAULT 0.00,
  PRIMARY KEY (`email`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- -------------------------------------------------------------
-- Flights, tickets, purchases
-- -------------------------------------------------------------
CREATE TABLE `flight` (
  `airline_name`      varchar(50)   NOT NULL,
  `flight_num`        int(11)       NOT NULL,
  `departure_airport` varchar(50)   NOT NULL,
  `departure_time`    datetime      NOT NULL,
  `arrival_airport`   varchar(50)   NOT NULL,
  `arrival_time`      datetime      NOT NULL,
  `price`             decimal(10,2) NOT NULL,
  `status`            varchar(50)   NOT NULL,
  `airplane_id`       varchar(50)   NOT NULL,
  PRIMARY KEY (`airline_name`, `flight_num`),
  FOREIGN KEY (`airline_name`, `airplane_id`)
      REFERENCES `airplane`(`airline_name`, `airplane_id`),
  FOREIGN KEY (`departure_airport`) REFERENCES `airport`(`airport_name`),
  FOREIGN KEY (`arrival_airport`)   REFERENCES `airport`(`airport_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- `customer_email` / `booking_agent_email` and AUTO_INCREMENT came from the
-- follow-up ALTER script and are folded in here.
CREATE TABLE `ticket` (
  `ticket_id`           int(11)     NOT NULL AUTO_INCREMENT,
  `airline_name`        varchar(50) NOT NULL,
  `flight_num`          int(11)     NOT NULL,
  `customer_email`      varchar(50) NOT NULL,
  `booking_agent_email` varchar(50) DEFAULT NULL,
  PRIMARY KEY (`ticket_id`),
  FOREIGN KEY (`airline_name`, `flight_num`)
      REFERENCES `flight`(`airline_name`, `flight_num`),
  CONSTRAINT `fk_customer_email`
      FOREIGN KEY (`customer_email`) REFERENCES `customer`(`email`),
  CONSTRAINT `fk_booking_agent_email`
      FOREIGN KEY (`booking_agent_email`) REFERENCES `booking_agent`(`email`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `purchases` (
  `ticket_id`        int(11)     NOT NULL,
  `customer_email`   varchar(50) NOT NULL,
  `booking_agent_id` int(11)     DEFAULT NULL,
  `purchase_date`    date        NOT NULL,
  PRIMARY KEY (`ticket_id`, `customer_email`),
  FOREIGN KEY (`ticket_id`)      REFERENCES `ticket`(`ticket_id`),
  FOREIGN KEY (`customer_email`) REFERENCES `customer`(`email`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
