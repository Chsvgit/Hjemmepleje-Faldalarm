-- GROUP BY samler målinger pr. dag. HAVING vælger dage med mindst 3 gyldige målinger.
SELECT (created_at AT TIME ZONE 'Europe/Copenhagen')::date AS dag,
       count(*) AS antal, round(avg(bpm), 1) AS gennemsnit
FROM measurements
WHERE device='PULSE-01' AND bpm IS NOT NULL
GROUP BY (created_at AT TIME ZONE 'Europe/Copenhagen')::date
HAVING count(*) >= 3
ORDER BY dag;
