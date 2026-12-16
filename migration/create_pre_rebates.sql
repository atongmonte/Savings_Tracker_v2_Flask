-- LEGACY SCHEMA ONLY: retained for reference. The application now uses
-- pre_rebate_headers and pre_rebate_lines. Use split_pre_rebates.py to migrate.
-- Independent of initiatives and rebates; safe to run again.
IF OBJECT_ID(N'dbo.pre_rebates', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.pre_rebates (
        id NVARCHAR(100) NOT NULL PRIMARY KEY,
        vendor NVARCHAR(255) NOT NULL,
        rebate_name NVARCHAR(255) NOT NULL,
        contract_id NVARCHAR(100) NULL,
        category_manager NVARCHAR(255) NULL,
        category NVARCHAR(100) NULL,
        schedule NVARCHAR(100) NULL,
        contract_start_date DATE NULL,
        contract_end_date DATE NULL,
        tracking_period_start_date DATE NULL,
        tracking_period_end_date DATE NULL,
        qualification_decision NVARCHAR(255) NULL,
        lead_time INT NULL,
        projected_date_of_rebate_receipt DATE NULL,
        rebate_value_projection NUMERIC(18,2) NULL,
        date_of_rebate_receipt DATE NULL,
        rebate_value_received NUMERIC(18,2) NULL,
        notes_about_the_contract NVARCHAR(MAX) NULL,
        notes_about_the_rebate NVARCHAR(MAX) NULL,
        created_by_id INT NOT NULL REFERENCES dbo.users(id),
        created_at DATETIME NOT NULL
    );
END;
