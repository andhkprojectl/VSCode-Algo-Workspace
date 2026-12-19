-- 

-- delete from ticker5min WHERE ticker = 'NQ' 

--  SELECT * FROM ticker5min WHERE ticker NOT IN ('NVDA', 'TSLA') ORDER BY DATETIME1 DESC;
-- SELECT * FROM ticker5min WHERE ticker IN ('NVDA') ORDER BY DATETIME1 DESC;
-- SELECT * FROM ticker5min WHERE ticker IN ('TSLA') ORDER BY DATETIME1 DESC;
--  SELECT * FROM ticker5min WHERE ticker IN ('ES') ORDER BY DATETIME1 DESC;
--   SELECT * FROM ticker5min WHERE ticker IN ('RTY') ORDER BY DATETIME1 DESC;
-- SELECT * FROM ticker5min WHERE ticker IN ('YM') ORDER BY DATETIME1 DESC;
--  delete  FROM ticker5min WHERE ticker IN ('ES') AND id = 158019

SELECT * FROM ticker1min WHERE ticker IN ('ES') ORDER BY DATETIME1 DESC;
-- SELECT * FROM ticker1min WHERE ticker IN ('NQ') ORDER BY DATETIME1 desc;

-- SELECT datetime1, OPEN, close, high, low, volume FROM ticker1min WHERE ticker IN ('ES') and DATETIME1  >= '2026-09-18' and DATETIME1 < '2026-09-22' ORDER BY DATETIME1 ;

-- delete  FROM ticker1min WHERE ticker IN ('ES') AND DATETIME1 >= '2026-05-01' AND DATETIME1 < '2026-05-02';

-- SELECT * FROM ticker1min WHERE ticker IN ('ES') ORDER BY volume, DATETIME1;
-- SELECT * FROM hkmarksix ORDER BY draw_date desc

-- SELECT * FROM ticker1min WHERE ticker IN ('NQ') ORDER BY DATETIME1 DESC;

-- SELECT distinct ticker FROM ticker1min