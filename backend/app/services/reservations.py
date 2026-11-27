from datetime import datetime
from decimal import Decimal
from typing import Dict, Any, List

async def calculate_monthly_revenue(property_id: str, tenant_id: str, month: int, year: int) -> Dict[str, Any]:
    """
    Calculates revenue for a specific calendar month *in the property's local time zone*.

    A booking belongs to the month in which it checks in locally. For example, a Paris check-in at
    2024-02-29 23:30 UTC is 2024-03-01 00:30 in Paris, so it counts toward March, not February.
    The month boundaries are built in the property's time zone inside SQL
    (`make_timestamp(...) AT TIME ZONE p.timezone`) instead of as naive/UTC datetimes.
    """
    from app.core.database_pool import db_pool
    from sqlalchemy import text

    await db_pool.initialize()
    async with db_pool.get_session() as session:
        result = await session.execute(
            text("""
                SELECT
                    COALESCE(SUM(r.total_amount), 0) AS total_revenue,
                    COUNT(r.id)                      AS reservation_count
                FROM properties p
                LEFT JOIN reservations r
                       ON r.property_id = p.id
                      AND r.tenant_id   = p.tenant_id
                      AND r.check_in_date >= (make_timestamp(:year, :month, 1, 0, 0, 0)
                                              AT TIME ZONE p.timezone)
                      AND r.check_in_date <  ((make_timestamp(:year, :month, 1, 0, 0, 0) + INTERVAL '1 month')
                                              AT TIME ZONE p.timezone)
                WHERE p.id = :property_id
                  AND p.tenant_id = :tenant_id
                GROUP BY p.id
            """),
            {"property_id": property_id, "tenant_id": tenant_id, "month": month, "year": year},
        )
        row = result.fetchone()

    total = Decimal(str(row.total_revenue)) if row else Decimal("0")
    return {
        "property_id": property_id,
        "tenant_id": tenant_id,
        "total": str(total),
        "currency": "USD",
        "count": row.reservation_count if row else 0,
        "month": month,
        "year": year,
    }

async def get_tenant_properties(tenant_id: str) -> List[Dict[str, Any]]:
    """
    Returns only the properties that belong to the given tenant.
    """
    from app.core.database_pool import db_pool
    from sqlalchemy import text

    await db_pool.initialize()
    async with db_pool.get_session() as session:
        result = await session.execute(
            text("""
                SELECT id, name, timezone
                FROM properties
                WHERE tenant_id = :tenant_id
                ORDER BY id
            """),
            {"tenant_id": tenant_id},
        )
        return [
            {"id": row.id, "name": row.name, "timezone": row.timezone}
            for row in result.fetchall()
        ]

async def calculate_total_revenue(property_id: str, tenant_id: str) -> Dict[str, Any]:
    """
    Aggregates revenue from database.
    """
    try:
        # Use the shared application-wide pool (initialized once, then reused)
        from app.core.database_pool import db_pool

        await db_pool.initialize()
        
        if db_pool.session_factory:
            async with db_pool.get_session() as session:
                # Use SQLAlchemy text for raw SQL
                from sqlalchemy import text
                
                query = text("""
                    SELECT 
                        property_id,
                        SUM(total_amount) as total_revenue,
                        COUNT(*) as reservation_count
                    FROM reservations 
                    WHERE property_id = :property_id AND tenant_id = :tenant_id
                    GROUP BY property_id
                """)
                
                result = await session.execute(query, {
                    "property_id": property_id, 
                    "tenant_id": tenant_id
                })
                row = result.fetchone()
                
                if row:
                    total_revenue = Decimal(str(row.total_revenue))
                    return {
                        "property_id": property_id,
                        "tenant_id": tenant_id,
                        "total": str(total_revenue),
                        "currency": "USD", 
                        "count": row.reservation_count
                    }
                else:
                    # No reservations found for this property
                    return {
                        "property_id": property_id,
                        "tenant_id": tenant_id,
                        "total": "0.00",
                        "currency": "USD",
                        "count": 0
                    }
        else:
            raise Exception("Database pool not available")
            
    except Exception as e:
        # Never fall back to mock figures: fake revenue that looks real is worse than an error,
        # and the old mock table ignored the tenant (it served the same numbers to every client).
        # Re-raising also means nothing gets written to the cache.
        print(f"Database error for {property_id} (tenant: {tenant_id}): {e}")
        raise
