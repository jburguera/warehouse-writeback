-- Figures of SPEC section 8, one row per (figure, target_system).
-- Everything is read from the working database: nothing is typed by hand.
-- "First" and "second" diff or real run follow run_id order.
-- A figure with no rows for a system is filled with 0 by writeback/report.py,
-- or shown as missing if its stage never ran.

WITH diffs AS (
    SELECT run_id, row_number() OVER (ORDER BY run_id) AS n FROM diff_runs
),
runs AS (
    SELECT run_id, mode,
           row_number() OVER (PARTITION BY mode ORDER BY run_id) AS n
    FROM worker_runs
),
puts AS (
    SELECT r.target_system, runs.mode, runs.n
    FROM api_requests AS r JOIN runs USING (run_id)
    WHERE r.method = 'PUT'
)
-- First diff: what yesterday's export showed.
SELECT s.figure, s.target_system, s.value
FROM diff_summary AS s JOIN diffs AS d USING (run_id)
WHERE d.n = 1
  AND s.figure IN ('target_records', 'intents_created', 'protected_differences')

-- Dry run: changes planned, and PUTs sent (must be none).
UNION ALL
SELECT 'dry_run_planned', target_system, count(*)
FROM dry_run_plan JOIN runs USING (run_id)
WHERE runs.n = 1 GROUP BY ALL
UNION ALL
SELECT 'dry_run_puts', target_system, count(*)
FROM puts WHERE mode = 'dry_run' GROUP BY ALL

-- Final state of every change in the outbox.
UNION ALL
SELECT 'status_done', target_system, count(*)
FROM outbox WHERE status = 'done' GROUP BY ALL
UNION ALL
SELECT 'status_failed_' || last_error, target_system, count(*)
FROM outbox WHERE status = 'failed' GROUP BY ALL
UNION ALL
SELECT 'status_' || status, target_system, count(*)
FROM outbox WHERE status IN ('verification_failed', 'conflict') GROUP BY ALL

-- Fields of done changes, except those found already applied (no PUT).
UNION ALL
SELECT 'fields_written', target_system, sum(len(json_keys(changes)))
FROM outbox
WHERE status = 'done' AND intent_id NOT IN (
    SELECT intent_id FROM audit_log WHERE action = 'skip_already_applied')
GROUP BY ALL

-- Every PUT sent in a real run, and those of the second and later runs.
UNION ALL
SELECT 'put_attempts', target_system, count(*)
FROM puts WHERE mode = 'run' GROUP BY ALL
UNION ALL
SELECT 'second_run_puts', target_system, count(*)
FROM puts WHERE mode = 'run' AND n >= 2 GROUP BY ALL

UNION ALL
SELECT 'audit_rows', target_system, count(*) FROM audit_log GROUP BY ALL

-- Second diff: today's live export against the golden record.
UNION ALL
SELECT CASE s.figure
           WHEN 'open_differences' THEN 'second_diff_open_differences'
           WHEN 'missing_in_target' THEN 'second_diff_missing_in_target'
           WHEN 'intents_created' THEN 'second_diff_new_intents'
       END,
       s.target_system, s.value
FROM diff_summary AS s JOIN diffs AS d USING (run_id)
WHERE d.n = 2
  AND s.figure IN ('open_differences', 'missing_in_target', 'intents_created')
