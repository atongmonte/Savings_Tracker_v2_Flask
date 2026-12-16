CREATE OR ALTER VIEW SavingsTracker.vw_PowerBI_PreRebates
AS
WITH AsOfDate AS (
    SELECT CAST(
        SYSDATETIMEOFFSET() AT TIME ZONE 'Eastern Standard Time'
        AS date
    ) AS as_of_date
),
ActiveLinks AS (
    SELECT lk.pre_rebate_line_id, COUNT(*) AS linked_rebate_count
    FROM savingstracker_v2_testdev.dbo.pre_rebate_rebate_links AS lk
    INNER JOIN savingstracker_v2_testdev.dbo.rebates AS r
        ON r.id = lk.rebate_id
    INNER JOIN savingstracker_v2_testdev.dbo.initiatives AS i
        ON i.id = r.initiative_id
    WHERE i.is_deleted = 0
      AND i.initiative_type = 'Rebate'
    GROUP BY lk.pre_rebate_line_id
),
FuturePeriods AS (
    -- Rank eligible future periods within the entire rebate program,
    -- before any Power BI filters are applied.
    SELECT l.id,
           ROW_NUMBER() OVER (
               PARTITION BY l.header_id
               ORDER BY l.tracking_period_start_date, l.line_number, l.id
           ) AS future_period_number
    FROM savingstracker_v2_testdev.dbo.pre_rebate_lines AS l
    CROSS JOIN AsOfDate AS d
    WHERE l.tracking_period_start_date > d.as_of_date
      AND (l.qualification_decision IS NULL
           OR l.qualification_decision <> 'Did Not Qualify')
      AND l.date_of_rebate_receipt IS NULL
      AND (l.projected_date_of_rebate_receipt IS NULL
           OR l.projected_date_of_rebate_receipt >= d.as_of_date)
)
SELECT
    h.header_id,
    l.id AS pre_rebate_line_id,
    l.line_number,

    -- Preserve historical identity overrides, including explicit NULLs.
    CASE WHEN ISJSON(l.source_identity) = 1
         THEN JSON_VALUE(l.source_identity, '$.vendor')
         ELSE h.vendor
    END AS vendor,
    CASE WHEN ISJSON(l.source_identity) = 1
         THEN JSON_VALUE(l.source_identity, '$.rebate_name')
         ELSE h.rebate_name
    END AS rebate_name,
    CASE WHEN ISJSON(l.source_identity) = 1
         THEN JSON_VALUE(l.source_identity, '$.contract_id')
         ELSE h.contract_id
    END AS contract_id,

    l.category_manager,
    l.category,
    l.schedule,
    l.contract_start_date,
    l.contract_end_date,
    l.tracking_period_start_date,
    l.tracking_period_end_date,
    YEAR(l.tracking_period_start_date) AS tracking_year,
    DATEPART(QUARTER, l.tracking_period_start_date) AS tracking_quarter,
    MONTH(l.tracking_period_start_date) AS tracking_month,
    l.qualification_decision,
    l.lead_time AS lead_time_days,
    l.projected_date_of_rebate_receipt,
    l.rebate_value_projection,
    l.date_of_rebate_receipt,
    l.rebate_value_received,

    CASE
        WHEN l.qualification_decision = 'Did Not Qualify'
            THEN 'Did Not Qualify'
        WHEN l.date_of_rebate_receipt IS NOT NULL
            THEN 'Received'
        WHEN l.projected_date_of_rebate_receipt < d.as_of_date
            THEN 'Overdue'
        WHEN l.tracking_period_start_date > d.as_of_date
            THEN CASE WHEN fp.future_period_number = 1
                      THEN 'Upcoming' ELSE 'Future Rebate' END
        WHEN l.tracking_period_end_date < d.as_of_date
            THEN CASE WHEN NULLIF(LTRIM(RTRIM(l.qualification_decision)), '') IS NULL
                      THEN 'In Measurement Period' ELSE 'Awaiting Receipt' END
        WHEN l.tracking_period_start_date <= d.as_of_date
            THEN 'Tracking'
        ELSE 'Registered'
    END AS rebate_status,

    DATEDIFF(DAY, d.as_of_date, l.tracking_period_end_date)
        AS days_to_calculation_period_end,
    CASE
        WHEN l.date_of_rebate_receipt IS NOT NULL THEN 0
        ELSE DATEDIFF(DAY, d.as_of_date, l.projected_date_of_rebate_receipt)
    END AS days_to_rebate_receipt,
    COALESCE(al.linked_rebate_count, 0) AS linked_rebate_count,
    CAST(CASE WHEN al.linked_rebate_count > 0 THEN 1 ELSE 0 END AS bit)
        AS has_linked_rebate,
    l.notes_about_the_contract,
    l.notes_about_the_rebate,
    l.created_by_id,
    u.full_name AS created_by_name,
    l.created_at,
    l.updated_at,
    d.as_of_date
FROM savingstracker_v2_testdev.dbo.pre_rebate_lines AS l
INNER JOIN savingstracker_v2_testdev.dbo.pre_rebate_headers AS h
    ON h.header_id = l.header_id
LEFT JOIN savingstracker_v2_testdev.dbo.users AS u
    ON u.id = l.created_by_id
LEFT JOIN ActiveLinks AS al
    ON al.pre_rebate_line_id = l.id
LEFT JOIN FuturePeriods AS fp
    ON fp.id = l.id
CROSS JOIN AsOfDate AS d;
GO
