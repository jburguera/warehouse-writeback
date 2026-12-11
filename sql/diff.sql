-- Compare the golden record with one target's export, field by field.
-- Inputs (temp tables built by writeback/diff.py, already in golden names):
--   golden_long(entity_id, person_id, field, value)
--   export_long(entity_id, field, value)
--   field_map(field, protected)
-- Output: one row per golden field that needs attention.
--   kind = 'missing'   the record is not in the export at all
--   kind = 'protected' a protected field differs (reported, never written)
--   kind = 'change'    a writable field differs
-- Values are compared after normalising, so a formatting-only difference
-- (case, spaces, phone separators) is not a difference.

WITH exported AS (
    SELECT DISTINCT entity_id FROM export_long
)
SELECT
    g.entity_id,
    g.person_id,
    g.field,
    CASE
        WHEN x.entity_id IS NULL THEN 'missing'
        WHEN m.protected THEN 'protected'
        ELSE 'change'
    END AS kind,
    e.value AS before,
    g.value AS after
FROM golden_long AS g
JOIN field_map AS m USING (field)
LEFT JOIN exported AS x ON x.entity_id = g.entity_id
LEFT JOIN export_long AS e ON e.entity_id = g.entity_id AND e.field = g.field
WHERE x.entity_id IS NULL
   OR norm_value(g.field, e.value) IS DISTINCT FROM norm_value(g.field, g.value)
ORDER BY g.entity_id, g.field
