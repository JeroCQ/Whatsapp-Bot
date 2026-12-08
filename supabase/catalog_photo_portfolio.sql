-- Existing Tanaka deployment. Fresh installations use bootstrap.sql.
-- NULL selects the existing primary file. The upload and the file itself remain unchanged.
ALTER TABLE public.catalog_assets
  ADD COLUMN IF NOT EXISTS portfolio_photo_ids text[] CHECK (cardinality(portfolio_photo_ids) BETWEEN 1 AND 10);
