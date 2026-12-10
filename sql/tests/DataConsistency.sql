
DROP TABLE IF EXISTS tc_result, tc_ids;
CREATE TEMP TABLE tc_result (
    seq        serial,
    test_case  text,
    check_name text,
    expected   text,
    actual     text,
    status     text
);

CREATE TEMP TABLE tc_ids AS
SELECT g,
       gen_random_uuid()                         AS tx_ok,
       gen_random_uuid()                         AS tx_bad,
       ('TCB' || lpad(g::text, 61, '0'))::char(64) AS cust_ok,
       ('TCX' || lpad(g::text, 61, '0'))::char(64) AS cust_bad
FROM generate_series(1, 100) AS g;
ALTER TABLE tc_ids ADD PRIMARY KEY (g);
ANALYZE tc_ids;

CREATE OR REPLACE FUNCTION pg_temp.tc_try(stmt text, count_sql text,
                                          OUT state text, OUT cname text, OUT saved bigint)
LANGUAGE plpgsql AS $f$
BEGIN
    BEGIN
        EXECUTE stmt;
        EXECUTE count_sql INTO saved;
        RAISE EXCEPTION 'tc_ok' USING ERRCODE = 'P0001';
    EXCEPTION WHEN OTHERS THEN
        IF SQLSTATE = 'P0001' AND SQLERRM = 'tc_ok' THEN
            state := 'accepted';
        ELSE
            GET STACKED DIAGNOSTICS cname = CONSTRAINT_NAME;
            state := SQLSTATE;
            EXECUTE count_sql INTO saved;
        END IF;
    END;
END
$f$;

DO $$
DECLARE
    n      CONSTANT int  := 100;
    v_day  CONSTANT date := DATE '2030-01-01';   -- no real sale on this day
    v_key  CONSTANT int  := 20300101;
    v_art  CONSTANT char(10) := 'TC00000001';    -- new article, test only
    art1   char(10);
    art2   char(10);
    art3   char(10);
    old_c  char(64);
    c_cus  bigint;
    c_tx   bigint;
    c_line bigint;
    r      record;
    t      record;
    res    jsonb := '[]';
    batch  text;
    cnt_cus  text := 'SELECT COUNT(*) FROM tc_ids i JOIN public.customer c ON c.customer_id = i.cust_bad';
    cnt_tx   text := 'SELECT COUNT(*) FROM tc_ids i JOIN public."transaction" t ON t.transaction_id = i.tx_bad';
    cnt_line text;
    cnt_fact text := 'SELECT COUNT(*) FROM tc_ids i JOIN star_schema.fact_sales f ON f.transaction_id = i.tx_ok';
BEGIN
    SELECT article_id INTO art1 FROM public.article ORDER BY article_id LIMIT 1;
    SELECT article_id INTO art2 FROM public.article ORDER BY article_id OFFSET 1 LIMIT 1;
    SELECT article_id INTO art3 FROM public.article ORDER BY article_id OFFSET 2 LIMIT 1;
    SELECT customer_id INTO old_c FROM public.customer LIMIT 1;
    cnt_line := format('SELECT COUNT(*) FROM tc_ids i JOIN public.contains c
                        ON c.transaction_id = i.tx_ok AND c.article_id = %L', art3);

    -- copy of sql/star_schema_load/05_fact_sales_batch.sql for the test day
    batch := format($b$
        INSERT INTO star_schema.fact_sales (
            transaction_id, customer_id, article_id, date_key,
            sales_channel_id, price, quantity, sales_revenue
        )
        SELECT t.transaction_id, t.customer_id, c.article_id,
               TO_CHAR(t.t_dat, 'YYYYMMDD')::INTEGER, t.sales_channel_id,
               c.price, c.quantity, c.price * c.quantity
        FROM public."transaction" AS t
        JOIN public.contains AS c ON c.transaction_id = t.transaction_id
        WHERE t.t_dat >= %L AND t.t_dat < %L
        ON CONFLICT (transaction_id, article_id) DO UPDATE SET
            customer_id = EXCLUDED.customer_id,
            date_key = EXCLUDED.date_key,
            sales_channel_id = EXCLUDED.sales_channel_id,
            price = EXCLUDED.price,
            quantity = EXCLUDED.quantity,
            sales_revenue = EXCLUDED.sales_revenue$b$, v_day, v_day + 1);

    BEGIN
        -- TC-I01  valid bulk insert is accepted (later tests build on this data)
        INSERT INTO public.customer (customer_id, age, club_member_status)
        SELECT cust_ok, 30, 'ACTIVE' FROM tc_ids;
        GET DIAGNOSTICS c_cus = ROW_COUNT;

        INSERT INTO public.article (article_id, price_base, product_code, graphical_appearance_no,
               colour_group_code, perceived_colour_value_id, perceived_colour_master_id,
               department_no, garment_group_no, index_code, section_no)
        SELECT v_art, price_base, product_code, graphical_appearance_no, colour_group_code,
               perceived_colour_value_id, perceived_colour_master_id, department_no,
               garment_group_no, index_code, section_no
        FROM public.article WHERE article_id = art1;

        INSERT INTO public."transaction" (transaction_id, customer_id, sales_channel_id, t_dat)
        SELECT tx_ok, cust_ok, 1 + g % 2, v_day FROM tc_ids;
        GET DIAGNOSTICS c_tx = ROW_COUNT;

        INSERT INTO public.contains (transaction_id, article_id, price, quantity)
        SELECT i.tx_ok, a.article_id, 0.0254237288, 1 + i.g % 3
        FROM tc_ids i CROSS JOIN (VALUES (art1), (art2), (v_art)) AS a(article_id);
        GET DIAGNOSTICS c_line = ROW_COUNT;

        res := res || jsonb_build_object('id', 'TC-I01',
            'what', 'Valid bulk: customers, transactions, contains lines',
            'exp', format('accepted, %s / %s / %s rows', n, n, 3 * n),
            'act', format('accepted, %s / %s / %s rows', c_cus, c_tx, c_line),
            'ok', c_cus = n AND c_tx = n AND c_line = 3 * n);

        -- TC-I02 - TC-I11  operational schema: one wrong row in 100
        FOR t IN
            SELECT * FROM (VALUES
            ('TC-I02', 'customer: last row age = 150', '23514', cnt_cus,
             format('INSERT INTO public.customer (customer_id, age)
                     SELECT cust_bad, CASE WHEN g = %s THEN 150 ELSE 30 END FROM tc_ids', n)),
            ('TC-I03', 'customer: last row repeats an existing customer_id', '23505', cnt_cus,
             format('INSERT INTO public.customer (customer_id, age)
                     SELECT CASE WHEN g = %s THEN %L ELSE cust_bad END, 30 FROM tc_ids', n, old_c)),
            ('TC-I04', 'transaction: last row sales_channel_id = 3', '23514', cnt_tx,
             format('INSERT INTO public."transaction" (transaction_id, customer_id, sales_channel_id, t_dat)
                     SELECT tx_bad, cust_ok, CASE WHEN g = %s THEN 3 ELSE 1 END, %L FROM tc_ids', n, v_day)),
            ('TC-I05', 'transaction: last row customer does not exist', '23503', cnt_tx,
             format('INSERT INTO public."transaction" (transaction_id, customer_id, sales_channel_id, t_dat)
                     SELECT tx_bad, CASE WHEN g = %s THEN repeat(''z'', 64) ELSE cust_ok END, 1, %L
                     FROM tc_ids', n, v_day)),
            ('TC-I06', 'transaction: last row t_dat NULL', '23502', cnt_tx,
             format('INSERT INTO public."transaction" (transaction_id, customer_id, sales_channel_id, t_dat)
                     SELECT tx_bad, cust_ok, 1, CASE WHEN g = %s THEN NULL ELSE %L::date END FROM tc_ids',
                    n, v_day)),
            ('TC-I07', 'contains: last row quantity = 0', '23514', cnt_line,
             format('INSERT INTO public.contains (transaction_id, article_id, price, quantity)
                     SELECT tx_ok, %L, 0.05, CASE WHEN g = %s THEN 0 ELSE 1 END FROM tc_ids', art3, n)),
            ('TC-I08', 'contains: last row price = -1', '23514', cnt_line,
             format('INSERT INTO public.contains (transaction_id, article_id, price, quantity)
                     SELECT tx_ok, %L, CASE WHEN g = %s THEN -1 ELSE 0.05 END, 1 FROM tc_ids', art3, n)),
            ('TC-I09', 'contains: last row article does not exist', '23503', cnt_line,
             format('INSERT INTO public.contains (transaction_id, article_id, price, quantity)
                     SELECT tx_ok, CASE WHEN g = %s THEN ''ZZZZZZZZZZ'' ELSE %L END, 0.05, 1 FROM tc_ids',
                    n, art3)),
            ('TC-I10', 'contains: last row transaction does not exist', '23503', cnt_line,
             format('INSERT INTO public.contains (transaction_id, article_id, price, quantity)
                     SELECT CASE WHEN g = %s THEN gen_random_uuid() ELSE tx_ok END, %L, 0.05, 1 FROM tc_ids',
                    n, art3)),
            ('TC-I11', 'contains: last row repeats (transaction_id, article_id)', '23505', cnt_line,
             format('INSERT INTO public.contains (transaction_id, article_id, price, quantity)
                     SELECT tx_ok, CASE WHEN g = %s THEN %L ELSE %L END, 0.05, 1 FROM tc_ids', n, art1, art3))
            ) AS v(id, what, expected, count_sql, stmt)
        LOOP
            r := pg_temp.tc_try(t.stmt, t.count_sql);
            res := res || jsonb_build_object('id', t.id, 'what', t.what,
                'exp', format('rejected %s, 0 of %s saved', t.expected, n),
                'act', format('%s, %s of %s saved', CASE WHEN r.state = 'accepted' THEN 'accepted'
                         ELSE concat_ws(' ', 'rejected', r.state, NULLIF(r.cname, '')) END, r.saved, n),
                'ok', r.state = t.expected AND r.saved = 0);
        END LOOP;

        -- TC-I12 - TC-I15  star_schema: run the fact batch with one dimension missing at a time
        INSERT INTO star_schema.dim_customer (customer_id, age, club_member_status)
        SELECT cust_ok, 30, 'ACTIVE' FROM tc_ids;
        INSERT INTO star_schema.dim_article
        SELECT a.article_id, a.price_base, p.product_code, p.prod_name, pt.product_type_no,
               pt.product_type_name, pt.product_group_name, a.graphical_appearance_no,
               a.colour_group_code, a.perceived_colour_value_id, a.perceived_colour_master_id,
               a.department_no, a.garment_group_no, a.index_code, ai.index_group_no, a.section_no
        FROM public.article a
        JOIN public.product p ON p.product_code = a.product_code
        JOIN public.product_type pt ON pt.product_type_no = p.product_type_no
        JOIN public.article_index ai ON ai.index_code = a.index_code
        WHERE a.article_id = v_art;

        r := pg_temp.tc_try(batch, cnt_fact);
        res := res || jsonb_build_object('id', 'TC-I12', 'what', 'Fact batch: day not in dim_date',
            'exp', format('rejected 23503 fact_sales_date_key_fkey, 0 of %s saved', 3 * n),
            'act', format('%s, %s of %s saved', CASE WHEN r.state = 'accepted' THEN 'accepted'
                         ELSE concat_ws(' ', 'rejected', r.state, NULLIF(r.cname, '')) END, r.saved, 3 * n),
            'ok', r.state = '23503' AND r.cname = 'fact_sales_date_key_fkey' AND r.saved = 0);

        INSERT INTO star_schema.dim_date VALUES (v_key, v_day, 1, 1, 1, 2030, 2);
        DELETE FROM star_schema.dim_customer d USING tc_ids i WHERE d.customer_id = i.cust_ok;

        r := pg_temp.tc_try(batch, cnt_fact);
        res := res || jsonb_build_object('id', 'TC-I13', 'what', 'Fact batch: new customers not in dim_customer',
            'exp', format('rejected 23503 fact_sales_customer_id_fkey, 0 of %s saved', 3 * n),
            'act', format('%s, %s of %s saved', CASE WHEN r.state = 'accepted' THEN 'accepted'
                         ELSE concat_ws(' ', 'rejected', r.state, NULLIF(r.cname, '')) END, r.saved, 3 * n),
            'ok', r.state = '23503' AND r.cname = 'fact_sales_customer_id_fkey' AND r.saved = 0);

        INSERT INTO star_schema.dim_customer (customer_id, age, club_member_status)
        SELECT cust_ok, 30, 'ACTIVE' FROM tc_ids;
        DELETE FROM star_schema.dim_article WHERE article_id = v_art;

        r := pg_temp.tc_try(batch, cnt_fact);
        res := res || jsonb_build_object('id', 'TC-I14', 'what', 'Fact batch: new article not in dim_article',
            'exp', format('rejected 23503 fact_sales_article_id_fkey, 0 of %s saved', 3 * n),
            'act', format('%s, %s of %s saved', CASE WHEN r.state = 'accepted' THEN 'accepted'
                         ELSE concat_ws(' ', 'rejected', r.state, NULLIF(r.cname, '')) END, r.saved, 3 * n),
            'ok', r.state = '23503' AND r.cname = 'fact_sales_article_id_fkey' AND r.saved = 0);

        INSERT INTO star_schema.dim_article
        SELECT a.article_id, a.price_base, p.product_code, p.prod_name, pt.product_type_no,
               pt.product_type_name, pt.product_group_name, a.graphical_appearance_no,
               a.colour_group_code, a.perceived_colour_value_id, a.perceived_colour_master_id,
               a.department_no, a.garment_group_no, a.index_code, ai.index_group_no, a.section_no
        FROM public.article a
        JOIN public.product p ON p.product_code = a.product_code
        JOIN public.product_type pt ON pt.product_type_no = p.product_type_no
        JOIN public.article_index ai ON ai.index_code = a.index_code
        WHERE a.article_id = v_art;

        r := pg_temp.tc_try(batch, cnt_fact);
        res := res || jsonb_build_object('id', 'TC-I15', 'what', 'Fact batch: all dimensions loaded',
            'exp', format('accepted, %s of %s saved', 3 * n, 3 * n),
            'act', format('%s, %s of %s saved', CASE WHEN r.state = 'accepted' THEN 'accepted'
                         ELSE concat_ws(' ', 'rejected', r.state, NULLIF(r.cname, '')) END, r.saved, 3 * n),
            'ok', r.state = 'accepted' AND r.saved = 3 * n);

        RAISE EXCEPTION 'tc_rollback' USING ERRCODE = 'P0001';
    EXCEPTION WHEN SQLSTATE 'P0001' THEN
        IF SQLERRM <> 'tc_rollback' THEN RAISE; END IF;
    END;

    INSERT INTO tc_result (test_case, check_name, expected, actual, status)
    SELECT e->>'id', e->>'what', e->>'exp', e->>'act',
           CASE WHEN (e->>'ok')::boolean THEN 'PASS' ELSE 'FAIL' END
    FROM jsonb_array_elements(res) AS e;
END
$$;

DO $$
DECLARE
    n_pass int;
    n_fail int;
    failed text;
BEGIN
    SELECT COUNT(*) FILTER (WHERE status = 'PASS'), COUNT(*) FILTER (WHERE status = 'FAIL'),
           string_agg(test_case, ', ' ORDER BY seq) FILTER (WHERE status = 'FAIL')
    INTO n_pass, n_fail, failed
    FROM tc_result;
    IF n_pass + n_fail < 15 THEN
        RAISE WARNING 'DATA CONSTRAINTS: only % of 15 checks ran, see the errors above', n_pass + n_fail;
    ELSIF n_fail = 0 THEN
        RAISE NOTICE 'DATA CONSTRAINTS: all % checks passed', n_pass;
    ELSE
        RAISE NOTICE 'DATA CONSTRAINTS: % passed, % FAILED (%)', n_pass, n_fail, failed;
    END IF;
END
$$;

SELECT test_case, check_name, expected, actual, status
FROM tc_result
ORDER BY seq;