-- Add optional location and landlord business details to user profiles.
-- Safe to apply repeatedly and leaves existing accounts unchanged.
ALTER TABLE users
    ADD COLUMN IF NOT EXISTS location_city text,
    ADD COLUMN IF NOT EXISTS location_postcode text,
    ADD COLUMN IF NOT EXISTS location_country text,
    ADD COLUMN IF NOT EXISTS business_name text,
    ADD COLUMN IF NOT EXISTS company_registration_number text,
    ADD COLUMN IF NOT EXISTS vat_number text,
    ADD COLUMN IF NOT EXISTS properties_managed integer
        CHECK (properties_managed >= 0);