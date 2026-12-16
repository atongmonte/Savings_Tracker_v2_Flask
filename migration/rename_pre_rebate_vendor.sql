-- Preserve all existing registrations while adopting the Vendor column name.
SET XACT_ABORT ON;
BEGIN TRANSACTION;
IF COL_LENGTH('dbo.pre_rebates', 'supplier') IS NOT NULL
   AND COL_LENGTH('dbo.pre_rebates', 'vendor') IS NULL
    EXEC sp_rename 'dbo.pre_rebates.supplier', 'vendor', 'COLUMN';
COMMIT TRANSACTION;
