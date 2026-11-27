# Debugging the Revenue Dashboard

These are my notes from investigating the client complaints in `ASSIGNMENT.md`. Each bug covers what I noticed, why it happened, what I changed, and how to show it's fixed. I fixed them one at a time, in this order.

---

## Bug 1: The dashboard was showing fake numbers

**Which complaint this explains:** Sunset Properties said *"the revenue numbers don't match our internal records."*

### What I noticed
I logged in as Sunset and clicked through every property. The numbers looked believable, but when I compared them with the actual database, Beach House Alpha was wrong:

- **Dashboard said:** $1,000.00 from 3 bookings
- **Database actually has:** $2,250.00 from 4 bookings

Then I found a hardcoded `mock_data` table in `reservations.py`, and **every number on the dashboard matched it exactly**. The dashboard wasn't reading the database at all. It was showing placeholder data.

The backend terminal also printed `Database error for prop-001 ...` on every page load, so something was failing quietly in the background.

### Why it happened
The revenue function in `reservations.py` tries to query the database, and if anything goes wrong it catches the error and **silently returns the fake numbers instead**. No error reaches the user, so the dashboard looks fine while showing made-up data.

The database query failed every single time, for four separate reasons. Any one of them alone would have broken it:

1. **It looked for settings that don't exist.** `database_pool.py` built the connection string from `settings.supabase_db_user`, `supabase_db_password`, and so on. None of those are defined in `config.py`; the real setting is `database_url`.
2. **It used the wrong kind of connection pool.** `QueuePool` only works with regular (synchronous) database code, but this app uses async code, which needs a different pool.
3. **`get_session()` was written as `async def`.** The code that calls it uses `async with db_pool.get_session()`, which doesn't work when the function is async.
4. **A required package was missing.** SQLAlchemy needs a library called `greenlet` for async database access, and it wasn't in `requirements.txt`.

There was also a smaller problem: every request created a brand-new connection pool instead of reusing one. That's slow and wasteful.

### What I changed
- **`backend/app/core/database_pool.py`**
  - Reads the real `DATABASE_URL` setting and converts it to the async format (`postgresql+asyncpg://`).
  - Removed `QueuePool`, so SQLAlchemy uses its proper async pool automatically.
  - Changed `get_session()` to a normal function, so `async with` works.
  - Made `initialize()` set the pool up only once, then reuse it.
- **`backend/app/services/reservations.py`**: uses the one shared pool instead of creating a new one on every request.
- **`backend/requirements.txt`**: changed `sqlalchemy` to `sqlalchemy[asyncio]`, which installs `greenlet` automatically.

### How I confirmed the fix ✅
1. Cleared the Redis cache (`redis-cli FLUSHALL`), because the old fake values were cached for 5 minutes.
2. Refreshed the dashboard as Sunset.
3. Beach House Alpha now shows **$2,250.00 from 4 bookings**, which matches the database. The `Database error` message is gone from the logs.

### Something interesting I hit along the way
After the fix, I briefly saw the fake numbers again. It turned out Postgres simply wasn't running. That proved the point: **the code shows fake data whenever the database is unreachable, for any reason.** That's dangerous for a finance dashboard, because a wrong number that looks real is worse than an error message. I deal with this fallback under Bug 2.

**For the video:** show the mock table in `reservations.py` next to the dashboard values, then the four problems in `database_pool.py`, then the corrected dashboard.

---

## Bug 2: Ocean Rentals could see Sunset's revenue (cache leak)

**Which complaint this explains:** Ocean Rentals said *"sometimes when we refresh the page, we see revenue numbers that look like they belong to another company."*

### What I noticed
Both companies have a property with the **same ID, `prop-001`**:
- Sunset's `prop-001` is **Beach House Alpha**: 4 bookings, $2,250.
- Ocean's `prop-001` is **Mountain Lodge Beta**: no bookings, so it should show $0.

To reproduce it:
1. Cleared the cache.
2. Logged in as Sunset and opened `prop-001`, which showed $2,250 from 4 bookings (correct for Sunset).
3. Logged out, logged in as Ocean, and opened `prop-001` without clearing the cache. It **also showed $2,250 from 4 bookings**, which is Sunset's private data.

### Why it happened
The revenue result is cached in Redis for 5 minutes, and the cache key was built from **only the property ID**:

```python
cache_key = f"revenue:{property_id}"     # e.g. "revenue:prop-001"
```

So when Sunset loaded `prop-001`, its numbers were saved under `revenue:prop-001`. When Ocean asked for `prop-001` shortly after, the backend found that key and returned Sunset's numbers without ever checking which company they belonged to.

This explains why the client said **"sometimes"**: it only happens if the other company viewed the same property ID within the last 5 minutes. The database query itself was fine, because it filters by tenant. The cache in front of it was the problem.

### What I changed
- **`backend/app/services/cache.py`**: the cache key now includes the tenant.

```python
cache_key = f"revenue:{tenant_id}:{property_id}"   # e.g. "revenue:tenant-a:prop-001"
```

Each company now gets its own separate cache entry, so one can never be served the other's data.

### How I confirmed the fix ✅
*(pending)* Repeat the same steps without clearing the cache in between: Sunset sees $2,250 / 4 bookings, and Ocean sees $0 / 0 bookings for its own `prop-001`.

**For the video:** reproduce the leak first (Sunset, then Ocean, same numbers), show the one-line cache key, apply the fix, then repeat the steps to show Ocean now sees its own data.

---

## Bug 3: Both clients saw the same (wrong) list of properties

**Which complaint this relates to:** Ocean's privacy concern, and general confusion about which numbers belong to whom.

### What I noticed
I logged in as Sunset and then as Ocean, and **both saw exactly the same 5 properties with exactly the same names**:

> Beach House Alpha, City Apartment Downtown, Country Villa Estate, Lakeside Cottage, Urban Loft Modern

According to the database, each company owns only three of these:

| Sunset Properties (tenant-a) | Ocean Rentals (tenant-b) |
|---|---|
| prop-001: Beach House Alpha | prop-001: **Mountain Lodge Beta** |
| prop-002: City Apartment Downtown | prop-004: Lakeside Cottage |
| prop-003: Country Villa Estate | prop-005: Urban Loft Modern |

So:
- Sunset was shown Ocean's property names (Lakeside Cottage, Urban Loft), which reveals another client's portfolio.
- Ocean was shown Sunset's property names, and its own `prop-001` was mislabelled "Beach House Alpha" when it's really "Mountain Lodge Beta".

### Why it happened
The dropdown list was **hardcoded in the frontend** (`Dashboard.tsx`), and the backend had no endpoint that returns a company's own properties. Every user got the same fixed list no matter who logged in.

### What I changed
- **Backend, `backend/app/services/reservations.py`**: added `get_tenant_properties(tenant_id)`, which reads the `properties` table filtered by the logged-in user's tenant.
- **Backend, `backend/app/api/v1/dashboard.py`**: added `GET /api/v1/dashboard/properties`. The tenant comes from the user's login token, never from the browser, so a user can't ask for another company's list.
- **Frontend, `frontend/src/lib/secureApi.ts`**: added `getDashboardProperties()`.
- **Frontend, `frontend/src/components/Dashboard.tsx`**: removed the hardcoded list. The dropdown now loads from the new endpoint and selects the company's first property automatically.

### How I confirmed the fix ✅
- Sunset now sees only Beach House Alpha, City Apartment Downtown and Country Villa Estate, which matches `seed.sql`.
- Ocean's list from the new endpoint is Mountain Lodge Beta, Lakeside Cottage and Urban Loft Modern, which also matches `seed.sql`.

**For the video:** show the hardcoded array in `Dashboard.tsx`, log in as both clients to show the identical list, then show the new endpoint and the corrected dropdown for each client.

---

## Bug 4: When the database was down, the dashboard made up numbers

**Which complaint this relates to:** both of them. It produces wrong totals (Sunset) and shows another company's figures (Ocean).

### What I noticed
I first hit this by accident during Bug 1: Postgres wasn't running, but the dashboard still showed confident-looking numbers. To reproduce it on purpose:

1. Stopped Postgres and cleared the cache.
2. Logged in as Ocean and requested revenue for Ocean's `prop-001` (Mountain Lodge Beta, which has **no bookings**).
3. The API answered `total_revenue: 1000.0, reservations_count: 3`.

So with the database **completely offline**, Ocean was shown $1,000 from 3 bookings. Those figures come from the hardcoded mock table, and they're Sunset's mock values for its own `prop-001`. Then I checked Redis: the fake result had been **cached under Ocean's key** (`revenue:tenant-b:prop-001`), so Ocean would keep seeing it for 5 minutes even after the database came back.

### Why it happened
`calculate_total_revenue()` in `reservations.py` wrapped the database query in `try/except`. On **any** error it returned numbers from a hardcoded `mock_data` table instead of reporting the problem. That table:
- is keyed only by property ID, so it ignores which company is asking;
- looks completely realistic, so nobody can tell it's fake;
- was cached like real data, so the fake numbers stuck around after the database recovered.

For a finance dashboard, a wrong number that looks right is the worst possible outcome. An error message is much safer.

### What I changed
- **`backend/app/services/reservations.py`**: deleted the mock fallback. If the query fails, the error is logged and re-raised. Because the error happens before the cache write, **nothing gets cached**.
- **`backend/app/api/v1/dashboard.py`**: the summary endpoint turns that failure into a clear `503 Revenue data is temporarily unavailable` response. The frontend already handles errors and shows "Failed to load revenue data".

### How I confirmed the fix ✅
- With Postgres stopped, the same request now returns `503: Revenue data is temporarily unavailable`, and the Redis key stays empty, so nothing fake is cached.
- With Postgres running again, Ocean's Mountain Lodge Beta shows the real **$0.00 / 0 reservations**.

**For the video:** stop Postgres, show the API returning $1,000 for Ocean while the database is off, show the cached fake value in Redis, then show the fix returning an error instead.

---

## Bug 5: March totals were wrong because of time zones

**Which complaint this explains:** Sunset said *"we're showing different totals for March."*

### What I noticed
There were actually three problems hiding behind this complaint:

1. **The dashboard couldn't show March at all.** It only ever showed an all-time total, even though the page says "Monthly performance insights".
2. **The monthly function was unfinished.** `calculate_monthly_revenue()` in `reservations.py` had the SQL written but commented out, and it always returned `0`. Nothing called it. Its SQL also used `tenant_id`, but the function didn't even take a `tenant_id` parameter.
3. **Its month boundaries ignored the property's time zone.** It built `datetime(2024, 3, 1)` with no time zone, so the database read the boundaries as **UTC**.

Point 3 is what causes the mismatch. I ran a query showing each booking's check-in time in both UTC and Paris time:

| Booking | Amount | Check-in (UTC) | Check-in (Paris) |
|---|---|---|---|
| res-tz-1 | 1,250.000 | **2024-02-29** 23:30 | **2024-03-01** 00:30 |
| res-dec-1 | 333.333 | 2024-03-15 10:00 | 2024-03-15 11:00 |
| res-dec-2 | 333.333 | 2024-03-16 10:00 | 2024-03-16 11:00 |
| res-dec-3 | 333.334 | 2024-03-17 10:00 | 2024-03-17 11:00 |

Beach House Alpha is in **Paris**. For the guest and for Sunset, `res-tz-1` checks in **just after midnight on March 1**. In UTC it's still **February 29**, so a UTC month filter puts it in February:

- **March in UTC (wrong):** $1,000.00 from 3 bookings
- **March in Paris time (what Sunset's records say):** $2,250.00 from 4 bookings

That's a $1,250 difference, more than half of the month's revenue.

### Why it happened
Months were calculated in UTC instead of each property's **local** time zone. The `properties` table already stores a `timezone` for each property (`Europe/Paris`, `America/New_York`), but the code never used it.

### What I changed
- **`backend/app/services/reservations.py`**: finished `calculate_monthly_revenue()`.
  - It now takes `tenant_id` and filters by it.
  - The month boundaries are built **in the property's own time zone**, inside SQL:
    ```sql
    r.check_in_date >= (make_timestamp(:year, :month, 1, 0, 0, 0) AT TIME ZONE p.timezone)
    ```
    This means "midnight on March 1 in Paris", and Postgres converts it to the correct instant. Properties in New York use New York midnight, and so on.
  - It returns $0 / 0 bookings (not an error) for months with no bookings.
- **`backend/app/services/cache.py`**: when a month is given, it uses the monthly calculation. The **month is now part of the cache key** too (e.g. `revenue:tenant-a:prop-001:2024-03`), so a March total can never be served as the all-time total or as another month.
- **`backend/app/api/v1/dashboard.py`**: `/dashboard/summary` accepts optional `month` and `year` parameters (both or neither).
- **Frontend**: added a **Month** picker on the dashboard (`Dashboard.tsx`), plus an "All time" button to clear it. The revenue card's title shows the selected period (`RevenueSummary.tsx`, `secureApi.ts`).

### How I confirmed the fix ✅
Checked through the API as Sunset:

| Request | Result |
|---|---|
| Beach House Alpha, all time | $2,250.00 / 4 bookings |
| Beach House Alpha, **March 2024** | **$2,250.00 / 4 bookings** (the Paris midnight booking is counted) |
| Beach House Alpha, February 2024 | $0.00 / 0 bookings |
| City Apartment Downtown, March 2024 | $4,975.50 / 4 bookings |

*(pending browser check)*

**For the video:** show the UTC vs Paris query result, explain the midnight booking, show the old placeholder function returning `0`, then pick March 2024 on the dashboard and show $2,250.

---

## Bugs found but not fixed yet

- **A few cents off:** amounts are stored with 3 decimal places and converted to a floating-point number before being sent to the browser.
