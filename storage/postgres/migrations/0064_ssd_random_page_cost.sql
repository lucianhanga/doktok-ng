-- SSD/NVMe planner tuning (#1043): default random_page_cost=4 (spinning disk) made Postgres avoid
-- the GIN tsv index and seq-scan + rank thousands of chunks per text query. Database-level setting
-- applies to new pool connections without restarting Postgres or rebuilding indexes.
DO $$
BEGIN
  EXECUTE format('ALTER DATABASE %I SET random_page_cost = 1.1', current_database());
END
$$;
