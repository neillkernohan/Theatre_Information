-- ============================================================
-- Updated stored procedure - 2026-12-20
-- Change: Show Detail comparison box 3 (Result 7 of
--         GetShowDetailData, previous same-type show) now uses
--         PROJECTED tickets and PROJECTED revenue, i.e. sold plus
--         reserved, at the same point in the previous show's run.
--
--   Prev_Tickets = seated seats net sold before @prev_cutoff
--                + GA tickets (no seat) net sold before @prev_cutoff
--                + distinct reserved seats reserved before @prev_cutoff
--                  that were not net sold before @prev_cutoff.
--
--   Prev_Revenue = SUM(Amount) for non-Reserve rows before @prev_cutoff
--                + Reserve_amount of Reserve rows made before @prev_cutoff
--                  whose seat was not net sold before @prev_cutoff.
--
--   "Net sold before the cutoff" is judged only from rows purchased
--   before @prev_cutoff, so a reservation that was converted to a sale
--   AFTER the cutoff still counts as reserved at the cutoff.
--
--   Everything else is unchanged from
--   migrations/005_rankings_include_reserved.sql.
--
-- Apply (example):
--   mysql -u <user> -p Theatre_Information < 006_prev_show_include_reserved.sql
-- ============================================================


-- 2. GetShowDetailData
-- ============================================================
DELIMITER $
DROP PROCEDURE IF EXISTS GetShowDetailData$
CREATE PROCEDURE GetShowDetailData(IN ShowName VARCHAR(256))
BEGIN

    -- --------------------------------------------------------
    -- Occupied seats for this show (current state)
    -- --------------------------------------------------------
    DROP TEMPORARY TABLE IF EXISTS tmp_detail_seats;
    CREATE TEMPORARY TABLE tmp_detail_seats AS
        SELECT Performance_date, Seat,
               SUBSTRING_INDEX(
                   GROUP_CONCAT(Person_type_edited ORDER BY Item_ID DESC SEPARATOR ','),
                   ',', 1
               ) AS Person_type_edited
        FROM Theatre_Information.Ticket_Info
        WHERE Show_name = ShowName
          AND Transaction_type != 'Reserve'
          AND Seat IS NOT NULL AND Seat != ''
        GROUP BY Performance_date, Seat
        HAVING SUM(Item_count) > 0;

    -- --------------------------------------------------------
    -- Reserved seats not already sold
    -- --------------------------------------------------------
    DROP TEMPORARY TABLE IF EXISTS tmp_detail_reserved;
    CREATE TEMPORARY TABLE tmp_detail_reserved AS
        SELECT Performance_date, Seat
        FROM Theatre_Information.Ticket_Info
        WHERE Show_name = ShowName
          AND Transaction_type = 'Reserve'
          AND Seat IS NOT NULL AND Seat != ''
          AND NOT EXISTS (
              SELECT 1 FROM tmp_detail_seats s
              WHERE s.Performance_date = Ticket_Info.Performance_date
                AND s.Seat = Ticket_Info.Seat
          )
        GROUP BY Performance_date, Seat;

    -- Pre-aggregate reserved per performance
    DROP TEMPORARY TABLE IF EXISTS tmp_detail_res_agg;
    CREATE TEMPORARY TABLE tmp_detail_res_agg AS
        SELECT Performance_date, COUNT(*) AS Reserved
        FROM tmp_detail_reserved
        GROUP BY Performance_date;

    SELECT COUNT(*) INTO @total_reserved FROM tmp_detail_reserved;

    -- --------------------------------------------------------
    -- Active performances: dates with net seats sold or held.
    -- Cancelled/phantom dates (everything exchanged or refunded
    -- away, nothing reserved) are excluded from performance
    -- counts, opening/closing dates and % of capacity.
    -- Same rule as GetSeasonShowTotals.
    -- --------------------------------------------------------
    DROP TEMPORARY TABLE IF EXISTS tmp_detail_perfs;
    CREATE TEMPORARY TABLE tmp_detail_perfs AS
        SELECT Performance_date
        FROM Theatre_Information.Ticket_Info
        WHERE Show_name = ShowName
        GROUP BY Performance_date
        HAVING SUM(CASE WHEN Transaction_type != 'Reserve' THEN Item_count ELSE 0 END) > 0
            OR SUM(Transaction_type = 'Reserve') > 0;

    -- A temp table can only be referenced once per statement,
    -- so pull the summary values into variables.
    SELECT MIN(Performance_date), MAX(Performance_date), COUNT(*)
      INTO @opening_date, @closing_date, @perf_count
    FROM tmp_detail_perfs;

    -- --------------------------------------------------------
    -- Result 0: Per-performance tickets (Regular/Senior/Youth/Total/Reserved)
    -- One row per active performance, even if nothing is sold yet.
    -- --------------------------------------------------------
    SELECT
        CASE
            WHEN TIME(p.Performance_date) = '13:30:00' THEN CONCAT(DATE_FORMAT(p.Performance_date, '%W, %M %e'), ' Matinee')
            WHEN TIME(p.Performance_date) = '19:30:00' THEN CONCAT(DATE_FORMAT(p.Performance_date, '%W, %M %e'), ' Evening')
            ELSE DATE_FORMAT(p.Performance_date, '%W, %M %e, %Y')
        END AS Perf_Label,
        SUM(CASE WHEN s.Person_type_edited = 'Regular' THEN 1 ELSE 0 END) AS Regular,
        SUM(CASE WHEN s.Person_type_edited = 'Senior'  THEN 1 ELSE 0 END) AS Senior,
        SUM(CASE WHEN s.Person_type_edited = 'Student' THEN 1 ELSE 0 END) AS Youth,
        COUNT(s.Seat)                                                       AS Total_Sold,
        COALESCE(r.Reserved, 0)                                            AS Reserved
    FROM tmp_detail_perfs p
    LEFT JOIN tmp_detail_seats s   ON s.Performance_date = p.Performance_date
    LEFT JOIN tmp_detail_res_agg r ON r.Performance_date = p.Performance_date
    GROUP BY p.Performance_date, r.Reserved
    ORDER BY p.Performance_date;

    -- --------------------------------------------------------
    -- Result 1: Overall totals + performance count
    -- --------------------------------------------------------
    SELECT
        SUM(CASE WHEN Person_type_edited = 'Regular' THEN 1 ELSE 0 END) AS Regular,
        SUM(CASE WHEN Person_type_edited = 'Senior'  THEN 1 ELSE 0 END) AS Senior,
        SUM(CASE WHEN Person_type_edited = 'Student' THEN 1 ELSE 0 END) AS Youth,
        COUNT(*)                                                          AS Total_Sold,
        @total_reserved                                                   AS Reserved,
        COUNT(*) + @total_reserved                                        AS Total_Booked,
        @perf_count                                                       AS Perf_Count
    FROM tmp_detail_seats;

    -- --------------------------------------------------------
    -- Result 2: Per-performance revenue (sold + reserved)
    -- --------------------------------------------------------
    SELECT
        CASE
            WHEN TIME(TI.Performance_date) = '13:30:00' THEN CONCAT(DATE_FORMAT(TI.Performance_date, '%W, %M %e'), ' Matinee')
            WHEN TIME(TI.Performance_date) = '19:30:00' THEN CONCAT(DATE_FORMAT(TI.Performance_date, '%W, %M %e'), ' Evening')
            ELSE DATE_FORMAT(TI.Performance_date, '%W, %M %e, %Y')
        END AS Perf_Label,
        SUM(CASE WHEN TI.Transaction_type != 'Reserve' THEN TI.Amount         ELSE 0 END) AS Revenue,
        SUM(CASE WHEN TI.Transaction_type =  'Reserve' THEN TI.Reserve_amount ELSE 0 END) AS Reserve_Revenue
    FROM Theatre_Information.Ticket_Info TI
    JOIN tmp_detail_perfs p ON p.Performance_date = TI.Performance_date
    WHERE TI.Show_name = ShowName
    GROUP BY TI.Performance_date
    ORDER BY TI.Performance_date;

    -- --------------------------------------------------------
    -- Result 3: Financial summary
    -- --------------------------------------------------------
    SELECT
        SUM(TI.Amount)                        AS Ticket_Revenue,
        SUM(TI.Per_item_fee)                  AS Per_Item_Fees,
        COALESCE(exp.Production_costs, 0)     AS Production_Costs,
        COALESCE(exp.Rights, 0)               AS Rights,
        SUM(TI.Amount)
            - SUM(TI.Per_item_fee)
            - COALESCE(exp.Production_costs, 0)
            - COALESCE(exp.Rights, 0)         AS Net_Income
    FROM Theatre_Information.Ticket_Info TI
    LEFT JOIN (
        SELECT e1.Show_name, e1.Production_costs, e1.Rights
        FROM Theatre_Information.Expenses e1
        INNER JOIN (
            SELECT Show_name, MAX(Update_date) AS Latest
            FROM Theatre_Information.Expenses
            GROUP BY Show_name
        ) e2 ON e1.Show_name = e2.Show_name AND e1.Update_date = e2.Latest
    ) exp ON TI.Show_name = exp.Show_name
    WHERE TI.Show_name = ShowName
      AND TI.Transaction_type != 'Reserve'
    GROUP BY exp.Production_costs, exp.Rights;

    -- --------------------------------------------------------
    -- Result 4: Show type, season, opening/closing dates
    -- --------------------------------------------------------
    SELECT
        COALESCE(ST.Show_type, 'Unknown') AS Show_type,
        TI.Season,
        CAST(@opening_date AS DATETIME)    AS Opening_Date,
        CAST(@closing_date AS DATETIME)    AS Closing_Date
    FROM Theatre_Information.Ticket_Info TI
    LEFT JOIN Theatre_Information.Show_Types ST ON TI.Show_name = ST.Show_name
    WHERE TI.Show_name = ShowName
    GROUP BY ST.Show_type, TI.Season;

    -- --------------------------------------------------------
    -- Determine show type for ranking queries
    -- --------------------------------------------------------
    SELECT ST.Show_type INTO @show_type
    FROM Theatre_Information.Show_Types ST
    WHERE ST.Show_name = ShowName
    LIMIT 1;

    -- --------------------------------------------------------
    -- Result 5: Ranked shows by projected tickets = sold + reserved not yet sold (same show type, all seasons)
    -- --------------------------------------------------------
    WITH correct_tickets AS (
        SELECT Show_name, COUNT(*) AS Tickets
        FROM (
            SELECT TI.Show_name, TI.Performance_date, TI.Seat
            FROM Theatre_Information.Ticket_Info TI
            WHERE TI.Transaction_type != 'Reserve'
              AND TI.Seat IS NOT NULL AND TI.Seat != ''
            GROUP BY TI.Show_name, TI.Performance_date, TI.Seat
            HAVING SUM(TI.Item_count) > 0
        ) seated
        GROUP BY Show_name
        UNION ALL
        SELECT Show_name, SUM(Item_count) AS Tickets
        FROM Theatre_Information.Ticket_Info
        WHERE Transaction_type != 'Reserve'
          AND (Seat IS NULL OR Seat = '')
        GROUP BY Show_name
        HAVING SUM(Item_count) > 0
    ),
    reserved_open AS (
        -- Reserved seats not already sold (same rule as tmp_detail_reserved:
        -- one row per Show/Performance/Seat, seated rows only, seat not net-sold)
        SELECT r.Show_name, r.Performance_date, r.Seat,
               SUM(r.Reserve_amount) AS Reserve_amount
        FROM Theatre_Information.Ticket_Info r
        WHERE r.Transaction_type = 'Reserve'
          AND r.Seat IS NOT NULL AND r.Seat != ''
          AND NOT EXISTS (
              SELECT 1
              FROM (
                  SELECT TI.Show_name, TI.Performance_date, TI.Seat
                  FROM Theatre_Information.Ticket_Info TI
                  WHERE TI.Transaction_type != 'Reserve'
                    AND TI.Seat IS NOT NULL AND TI.Seat != ''
                  GROUP BY TI.Show_name, TI.Performance_date, TI.Seat
                  HAVING SUM(TI.Item_count) > 0
              ) s
              WHERE s.Show_name = r.Show_name
                AND s.Performance_date = r.Performance_date
                AND s.Seat = r.Seat
          )
        GROUP BY r.Show_name, r.Performance_date, r.Seat
    ),
    show_totals AS (
        SELECT Show_name, SUM(Tickets) AS Total_Tickets
        FROM (
            SELECT Show_name, Tickets FROM correct_tickets
            UNION ALL
            SELECT Show_name, COUNT(*) AS Tickets
            FROM reserved_open
            GROUP BY Show_name
        ) sold_and_reserved
        GROUP BY Show_name
    )
    SELECT st.Show_name, st.Total_Tickets,
           RANK() OVER (ORDER BY st.Total_Tickets DESC) AS Rank_Num
    FROM show_totals st
    JOIN Theatre_Information.Show_Types stype ON st.Show_name = stype.Show_name
    WHERE stype.Show_type = @show_type
    ORDER BY st.Total_Tickets DESC;

    -- --------------------------------------------------------
    -- Result 6: Ranked shows by projected revenue = sold revenue + reserved revenue (same show type, all seasons)
    -- --------------------------------------------------------
    WITH sold_rev AS (
        SELECT TI.Show_name, SUM(TI.Amount) AS Revenue
        FROM Theatre_Information.Ticket_Info TI
        WHERE TI.Transaction_type != 'Reserve'
        GROUP BY TI.Show_name
    ),
    reserved_open AS (
        -- Reserved seats not already sold (same rule as tmp_detail_reserved:
        -- one row per Show/Performance/Seat, seated rows only, seat not net-sold)
        SELECT r.Show_name, r.Performance_date, r.Seat,
               SUM(r.Reserve_amount) AS Reserve_amount
        FROM Theatre_Information.Ticket_Info r
        WHERE r.Transaction_type = 'Reserve'
          AND r.Seat IS NOT NULL AND r.Seat != ''
          AND NOT EXISTS (
              SELECT 1
              FROM (
                  SELECT TI.Show_name, TI.Performance_date, TI.Seat
                  FROM Theatre_Information.Ticket_Info TI
                  WHERE TI.Transaction_type != 'Reserve'
                    AND TI.Seat IS NOT NULL AND TI.Seat != ''
                  GROUP BY TI.Show_name, TI.Performance_date, TI.Seat
                  HAVING SUM(TI.Item_count) > 0
              ) s
              WHERE s.Show_name = r.Show_name
                AND s.Performance_date = r.Performance_date
                AND s.Seat = r.Seat
          )
        GROUP BY r.Show_name, r.Performance_date, r.Seat
    ),
    rev_totals AS (
        SELECT Show_name, SUM(Revenue) AS Revenue
        FROM (
            SELECT Show_name, Revenue FROM sold_rev
            UNION ALL
            SELECT Show_name, SUM(Reserve_amount) AS Revenue
            FROM reserved_open
            GROUP BY Show_name
        ) sold_and_reserved
        GROUP BY Show_name
    )
    SELECT rt.Show_name, rt.Revenue,
           RANK() OVER (ORDER BY rt.Revenue DESC) AS Rank_Num
    FROM rev_totals rt
    JOIN Theatre_Information.Show_Types stype ON rt.Show_name = stype.Show_name
    WHERE stype.Show_type = @show_type
    ORDER BY rt.Revenue DESC;

    -- --------------------------------------------------------
    -- Result 7: Previous same-type show comparison (PROJECTED)
    -- Projected tickets and projected revenue (sold + reserved) for the
    -- previous show of the same type, measured at the same
    -- days-before/after-opening offset as today.
    -- Uses correct seated counting up to the cutoff purchase date, plus
    -- GA tickets, plus reservations made before the cutoff whose seat was
    -- not yet net sold before the cutoff.
    -- --------------------------------------------------------
    SET @this_opening = @opening_date;

    SET @days_diff = DATEDIFF(@this_opening, CURDATE());  -- negative = show has opened

    -- Previous show of same type (most recent before this one)
    SELECT TI.Show_name INTO @prev_show
    FROM Theatre_Information.Ticket_Info TI
    JOIN Theatre_Information.Show_Types ST ON TI.Show_name = ST.Show_name
    WHERE ST.Show_type = @show_type
      AND TI.Performance_date < @this_opening
    GROUP BY TI.Show_name
    ORDER BY MAX(TI.Performance_date) DESC
    LIMIT 1;

    -- Opening of the previous show, using the same active-performance rule
    SELECT MIN(Performance_date) INTO @prev_opening
    FROM (
        SELECT Performance_date
        FROM Theatre_Information.Ticket_Info
        WHERE Show_name = @prev_show
        GROUP BY Performance_date
        HAVING SUM(CASE WHEN Transaction_type != 'Reserve' THEN Item_count ELSE 0 END) > 0
            OR SUM(Transaction_type = 'Reserve') > 0
    ) prev_perfs;

    -- Cutoff: same days-before-opening offset applied to previous show
    SET @prev_cutoff = DATE_SUB(@prev_opening, INTERVAL @days_diff DAY);

    -- Seats of the previous show that were net sold before the cutoff
    DROP TEMPORARY TABLE IF EXISTS tmp_prev_sold_seats;
    CREATE TEMPORARY TABLE tmp_prev_sold_seats AS
        SELECT Performance_date, Seat
        FROM Theatre_Information.Ticket_Info
        WHERE Show_name = @prev_show
          AND Transaction_type != 'Reserve'
          AND Seat IS NOT NULL AND Seat != ''
          AND DATE(Purchase_date) < @prev_cutoff
        GROUP BY Performance_date, Seat
        HAVING SUM(Item_count) > 0;

    -- Seated tickets net sold before the cutoff
    SELECT COUNT(*) INTO @prev_sold_tickets
    FROM tmp_prev_sold_seats;

    -- GA tickets (no seat) net sold before the cutoff
    SELECT COALESCE(SUM(ga.Tickets), 0) INTO @prev_ga_tickets
    FROM (
        SELECT SUM(Item_count) AS Tickets
        FROM Theatre_Information.Ticket_Info
        WHERE Show_name = @prev_show
          AND Transaction_type != 'Reserve'
          AND (Seat IS NULL OR Seat = '')
          AND DATE(Purchase_date) < @prev_cutoff
        HAVING SUM(Item_count) > 0
    ) ga;

    -- Reserved seats held before the cutoff that were not yet net sold
    -- before the cutoff (a reservation later converted to a sale still
    -- counts as reserved at the cutoff, matching "projected" at that point)
    SELECT COUNT(*) INTO @prev_res_tickets
    FROM (
        SELECT r.Performance_date, r.Seat
        FROM Theatre_Information.Ticket_Info r
        WHERE r.Show_name = @prev_show
          AND r.Transaction_type = 'Reserve'
          AND r.Seat IS NOT NULL AND r.Seat != ''
          AND DATE(r.Purchase_date) < @prev_cutoff
          AND NOT EXISTS (
              SELECT 1 FROM tmp_prev_sold_seats s
              WHERE s.Performance_date = r.Performance_date
                AND s.Seat = r.Seat
          )
        GROUP BY r.Performance_date, r.Seat
    ) prev_reserved;

    -- Revenue from sales (net of refunds) before the cutoff
    SELECT COALESCE(SUM(Amount), 0) INTO @prev_sold_rev
    FROM Theatre_Information.Ticket_Info
    WHERE Show_name = @prev_show
      AND Transaction_type != 'Reserve'
      AND DATE(Purchase_date) < @prev_cutoff;

    -- Reserve_amount of reservations made before the cutoff whose seat
    -- was not yet net sold before the cutoff
    SELECT COALESCE(SUM(r.Reserve_amount), 0) INTO @prev_res_rev
    FROM Theatre_Information.Ticket_Info r
    WHERE r.Show_name = @prev_show
      AND r.Transaction_type = 'Reserve'
      AND DATE(r.Purchase_date) < @prev_cutoff
      AND NOT EXISTS (
          SELECT 1 FROM tmp_prev_sold_seats s
          WHERE s.Performance_date = r.Performance_date
            AND s.Seat = r.Seat
      );

    SELECT
        @prev_show                                                     AS Prev_Show,
        @days_diff                                                     AS Days_Diff,
        @prev_sold_tickets + @prev_ga_tickets + @prev_res_tickets      AS Prev_Tickets,
        @prev_sold_rev + @prev_res_rev                                 AS Prev_Revenue;

    -- --------------------------------------------------------
    -- Result 8: Overall ranking by projected tickets = sold + reserved not yet sold (all show types)
    -- --------------------------------------------------------
    WITH correct_tickets_all AS (
        SELECT Show_name, COUNT(*) AS Tickets
        FROM (
            SELECT TI.Show_name, TI.Performance_date, TI.Seat
            FROM Theatre_Information.Ticket_Info TI
            WHERE TI.Transaction_type != 'Reserve'
              AND TI.Seat IS NOT NULL AND TI.Seat != ''
            GROUP BY TI.Show_name, TI.Performance_date, TI.Seat
            HAVING SUM(TI.Item_count) > 0
        ) seated
        GROUP BY Show_name
        UNION ALL
        SELECT Show_name, SUM(Item_count) AS Tickets
        FROM Theatre_Information.Ticket_Info
        WHERE Transaction_type != 'Reserve'
          AND (Seat IS NULL OR Seat = '')
        GROUP BY Show_name
        HAVING SUM(Item_count) > 0
    ),
    reserved_open AS (
        -- Reserved seats not already sold (same rule as tmp_detail_reserved:
        -- one row per Show/Performance/Seat, seated rows only, seat not net-sold)
        SELECT r.Show_name, r.Performance_date, r.Seat,
               SUM(r.Reserve_amount) AS Reserve_amount
        FROM Theatre_Information.Ticket_Info r
        WHERE r.Transaction_type = 'Reserve'
          AND r.Seat IS NOT NULL AND r.Seat != ''
          AND NOT EXISTS (
              SELECT 1
              FROM (
                  SELECT TI.Show_name, TI.Performance_date, TI.Seat
                  FROM Theatre_Information.Ticket_Info TI
                  WHERE TI.Transaction_type != 'Reserve'
                    AND TI.Seat IS NOT NULL AND TI.Seat != ''
                  GROUP BY TI.Show_name, TI.Performance_date, TI.Seat
                  HAVING SUM(TI.Item_count) > 0
              ) s
              WHERE s.Show_name = r.Show_name
                AND s.Performance_date = r.Performance_date
                AND s.Seat = r.Seat
          )
        GROUP BY r.Show_name, r.Performance_date, r.Seat
    ),
    all_totals AS (
        SELECT Show_name, SUM(Tickets) AS Total_Tickets
        FROM (
            SELECT Show_name, Tickets FROM correct_tickets_all
            UNION ALL
            SELECT Show_name, COUNT(*) AS Tickets
            FROM reserved_open
            GROUP BY Show_name
        ) sold_and_reserved
        GROUP BY Show_name
    )
    SELECT at.Show_name,
           COALESCE(stype.Show_type, 'Unknown') AS Show_type,
           at.Total_Tickets,
           RANK() OVER (ORDER BY at.Total_Tickets DESC) AS Rank_Num
    FROM all_totals at
    LEFT JOIN Theatre_Information.Show_Types stype ON at.Show_name = stype.Show_name
    ORDER BY at.Total_Tickets DESC;

    -- --------------------------------------------------------
    -- Result 9: Overall ranking by projected revenue = sold revenue + reserved revenue (all show types)
    -- --------------------------------------------------------
    WITH sold_rev AS (
        SELECT TI.Show_name, SUM(TI.Amount) AS Revenue
        FROM Theatre_Information.Ticket_Info TI
        WHERE TI.Transaction_type != 'Reserve'
        GROUP BY TI.Show_name
    ),
    reserved_open AS (
        -- Reserved seats not already sold (same rule as tmp_detail_reserved:
        -- one row per Show/Performance/Seat, seated rows only, seat not net-sold)
        SELECT r.Show_name, r.Performance_date, r.Seat,
               SUM(r.Reserve_amount) AS Reserve_amount
        FROM Theatre_Information.Ticket_Info r
        WHERE r.Transaction_type = 'Reserve'
          AND r.Seat IS NOT NULL AND r.Seat != ''
          AND NOT EXISTS (
              SELECT 1
              FROM (
                  SELECT TI.Show_name, TI.Performance_date, TI.Seat
                  FROM Theatre_Information.Ticket_Info TI
                  WHERE TI.Transaction_type != 'Reserve'
                    AND TI.Seat IS NOT NULL AND TI.Seat != ''
                  GROUP BY TI.Show_name, TI.Performance_date, TI.Seat
                  HAVING SUM(TI.Item_count) > 0
              ) s
              WHERE s.Show_name = r.Show_name
                AND s.Performance_date = r.Performance_date
                AND s.Seat = r.Seat
          )
        GROUP BY r.Show_name, r.Performance_date, r.Seat
    ),
    all_rev AS (
        SELECT Show_name, SUM(Revenue) AS Revenue
        FROM (
            SELECT Show_name, Revenue FROM sold_rev
            UNION ALL
            SELECT Show_name, SUM(Reserve_amount) AS Revenue
            FROM reserved_open
            GROUP BY Show_name
        ) sold_and_reserved
        GROUP BY Show_name
    )
    SELECT ar.Show_name,
           COALESCE(stype.Show_type, 'Unknown') AS Show_type,
           ar.Revenue,
           RANK() OVER (ORDER BY ar.Revenue DESC) AS Rank_Num
    FROM all_rev ar
    LEFT JOIN Theatre_Information.Show_Types stype ON ar.Show_name = stype.Show_name
    ORDER BY ar.Revenue DESC;

    DROP TEMPORARY TABLE IF EXISTS tmp_detail_seats;
    DROP TEMPORARY TABLE IF EXISTS tmp_detail_reserved;
    DROP TEMPORARY TABLE IF EXISTS tmp_detail_res_agg;
    DROP TEMPORARY TABLE IF EXISTS tmp_detail_perfs;
    DROP TEMPORARY TABLE IF EXISTS tmp_prev_sold_seats;

END$
DELIMITER ;
