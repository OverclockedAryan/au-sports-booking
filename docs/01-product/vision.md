# Product Vision

## Vision Statement
To provide a seamless, 100% digital, same-day sports facility booking experience for currently enrolled Ahmedabad University students—eliminating physical registration desk visits and paper registers while ensuring fair venue access and accurate historical records.

## Problem Statement
Currently, students must visit the sports registration desk in person to reserve facilities. This process is:
- Time-consuming and inconvenient for students
- Manual, repetitive, and paper-based for administrators
- Lacking in data visibility (no searchable history or monthly utilization statistics)
- Inefficient for communicating real-time court availability and team training blocks

## Solution
A web-based BookMyShow-style booking system where:
- Students reserve sports venues (Badminton, Table Tennis, Basketball, Football, Hockey, etc.) within configurable operating hours (default **8:00 AM – 8:00 PM IST**). Shared courts (e.g., a badminton court) have a set number of spots per slot and each student books their own spot, inviting friends with a link; other courts are booked as a whole.
- Fair-usage limits (default **1 hour per sport per student per day**, configurable via `system_settings`) are enforced automatically.
- Users are verified digitally by reception/admin staff from their AU ID card, and verification expires every 6 months (renewed at the Reception Desk, with the terms accepted again) so graduates lose access within 6 months at most.
- Sports staff work in three roles — **Super admin** (full control: booking rules, courts, programmes, staff, court blocking and activity log), **Reception admin** (ID checks, court blocking for WSP/team training/maintenance, no-shows and day-to-day bookings), and **View only** (see everything, change nothing) — with booking history and usage analytics available to all of them.

## Target Users
1. **Students** — Currently enrolled Ahmedabad University students (`@ahduni.edu.in`) booking sports facilities for same-day play.
2. **Sports Staff** — Sports department staff in one of three roles: the sports office manager (**Super admin**), front desk / sports staff who verify students from their AU ID card and handle the day's bookings (**Reception admin**), and coaches, wardens, and finance staff who only need to look (**View only**).

## Success Metrics
- **Zero** paper-register entries for routine daily student bookings post-launch.
- **Under 30 seconds** to complete a repeat booking on desktop or mobile.
- **100%** automated enforcement of configured daily student sport limits (default 1 hour/sport/day).
- **100%** real-time visibility of admin training blocks and monthly utilization metrics.
