# Milestone 4 — Demo, Presentation, and Documentation

**Course:** BBF302E Database Systems — Fall 2026  
**Team:** The Boyz  
**Project:** Group Travel Expense & Activity Planner

## Overview

Milestone 4 covers the final database design, the Flask application, the project presentation and the live demo.

## Files

- [Final report](Milestone4.pdf) — Database design, normalization, CRUD operations, complex queries, Flask implementation, tests and team contributions.
- [Presentation slides](Milestone4%20Presentation.pdf) — A group trip example covering membership, reservations, voting, expense splits and payment confirmation.
- [Chen_ER_Diagram.drawio](Chen_ER_Diagram.drawio) — Editable conceptual ER diagram for diagrams.net.
- [Chen_ER_Diagram.png](Chen_ER_Diagram.png) — High-resolution PNG export of the diagram.

## Completed Work

- Mapped the ten PostgreSQL tables to a conceptual ER diagram using Chen/EER notation.
- Documented 21 relationships, their cardinalities and participation constraints.
- Identified four weak entities and their seven identifying relationships.

## Report guide

- Section 3 explains functional dependencies, BCNF and the decomposition of shared expenses.
- Section 4 pairs CRUD operations and the seven complex SQL queries with examples and results.
- Sections 5 and 6 cover Flask routes, access control, setup, testing and technical challenges.

## Implementation

- [app/](../../app/) — Flask routes, templates and static files.
- [db/](../../db/) — PostgreSQL schema, triggers, seed scripts and SQL queries.
- [tests/](../../tests/) — Application and concurrency tests.

See the [main README](../../README.md) for setup and execution instructions.
