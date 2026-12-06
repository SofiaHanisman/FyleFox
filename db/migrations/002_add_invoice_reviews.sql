ALTER TABLE invoices ADD COLUMN IF NOT EXISTS file_name text;
ALTER TABLE invoices ADD COLUMN IF NOT EXISTS ai_review jsonb;