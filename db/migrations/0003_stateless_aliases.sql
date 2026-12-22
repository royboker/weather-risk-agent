-- State-less aliases ("dallas") created before the loader kept the alternatives a state-less
-- search finds. Hubs were loaded with their state, so their rows have no other-state
-- alternatives, and an alias hit skips the search. Dropping these cached aliases makes the
-- next state-less ask search once and store the alternatives ("Kansas City" -> also KS).
-- Aliases are only a cache: no data is lost.
DELETE FROM location_aliases
WHERE alias NOT LIKE '%|%'
  AND location_id IN (SELECT id FROM locations WHERE alternatives IS NULL OR alternatives = '[]');
