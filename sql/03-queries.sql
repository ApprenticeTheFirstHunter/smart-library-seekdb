-- =============================================================
-- 演示与答辩用查询集（全部在 SeekDB 1.4.0 上实测可执行）
-- 用法：mysql -h127.0.0.1 -P2881 -uroot smartlib < sql/03-queries.sql
-- 说明：带 :query 的参数在应用层由 PyMySQL 绑定，这里用字面量便于手工演示
-- =============================================================
USE smartlib;

-- -------------------------------------------------------------
-- Q1 多表 JOIN：图书 + 分类 + 作者聚合（服务端列表页使用的形态）
-- -------------------------------------------------------------
SELECT b.book_id,
       b.title,
       c.name AS category_name,
       (SELECT GROUP_CONCAT(a.name ORDER BY ba.author_order SEPARATOR '、')
          FROM book_author ba JOIN author a ON a.author_id = ba.author_id
         WHERE ba.book_id = b.book_id) AS authors,
       b.total_copies,
       b.available_copies
  FROM book b
  JOIN category c ON c.category_id = b.category_id
 WHERE b.status = 'on_shelf'
 ORDER BY b.book_id
 LIMIT 10;

-- -------------------------------------------------------------
-- Q2 分类自连接：查看「文学」下的二级分类
-- -------------------------------------------------------------
SELECT child.category_id, child.name AS child_name, parent.name AS parent_name
  FROM category child
  JOIN category parent ON parent.category_id = child.parent_id
 WHERE parent.name = '文学';

-- -------------------------------------------------------------
-- Q3 借阅流水：借阅 + 读者 + 图书 三表关联
-- -------------------------------------------------------------
SELECT l.loan_id, r.name AS reader_name, r.reader_no,
       b.title, l.borrow_date, l.due_date,
       l.status, l.fine
  FROM loan l
  JOIN reader r ON r.reader_id = l.reader_id
  JOIN book b   ON b.book_id   = l.book_id
 WHERE l.status = 'borrowing'
 ORDER BY l.due_date;

-- -------------------------------------------------------------
-- Q4 聚合统计：近 90 天热门图书
-- -------------------------------------------------------------
SELECT b.book_id, b.title, COUNT(l.loan_id) AS loan_count
  FROM book b
  LEFT JOIN loan l
         ON l.book_id = b.book_id
        AND l.borrow_date >= DATE_SUB(NOW(), INTERVAL 90 DAY)
 GROUP BY b.book_id, b.title
 ORDER BY loan_count DESC, b.book_id
 LIMIT 10;

-- -------------------------------------------------------------
-- Q5 逾期清单（含逾期天数与预估罚金）
-- -------------------------------------------------------------
SELECT l.loan_id, r.name AS reader_name, b.title,
       l.due_date,
       DATEDIFF(NOW(), l.due_date) AS overdue_days,
       ROUND(DATEDIFF(NOW(), l.due_date) * 0.20, 2) AS estimated_fine
  FROM loan l
  JOIN reader r ON r.reader_id = l.reader_id
  JOIN book b   ON b.book_id   = l.book_id
 WHERE l.status = 'borrowing'
   AND l.due_date < NOW()
 ORDER BY overdue_days DESC;

-- -------------------------------------------------------------
-- Q6 分组统计：各分类的书目数、册数与在借数
-- -------------------------------------------------------------
SELECT c.name AS category_name,
       COUNT(b.book_id) AS book_count,
       COALESCE(SUM(b.total_copies), 0) AS copies,
       COALESCE(SUM(b.total_copies - b.available_copies), 0) AS borrowed
  FROM category c
  LEFT JOIN book b ON b.category_id = c.category_id
 GROUP BY c.name
 ORDER BY book_count DESC;

-- -------------------------------------------------------------
-- Q7 读者借阅排行（窗口函数前的经典 GROUP BY 写法）
-- -------------------------------------------------------------
SELECT r.reader_no, r.name,
       COUNT(l.loan_id) AS total_loans,
       SUM(CASE WHEN l.status = 'borrowing' THEN 1 ELSE 0 END) AS active_loans,
       SUM(l.fine) AS fine_total
  FROM reader r
  LEFT JOIN loan l ON l.reader_id = r.reader_id
 WHERE r.role = 'reader'
 GROUP BY r.reader_no, r.name
 ORDER BY total_loans DESC, r.reader_no;

-- -------------------------------------------------------------
-- Q8 向量检索：语义找书（带分类与在架过滤）
--    注意：cosine_distance 越小越相近；此处用子查询取参考向量，故为精确检索。
--    生产查询由应用绑定 512 维字面量并加 APPROXIMATE，可命中 HNSW 索引（见 scripts/check_vector_index.py）
-- -------------------------------------------------------------
SELECT v.book_id, MIN(v.dist) AS best_dist
  FROM (SELECT bv.book_id,
               cosine_distance(bv.embedding,
                               (SELECT embedding FROM book_vector WHERE book_id = 9)) AS dist
          FROM book_vector bv                       -- 以《三体》向量作为查询向量演示
          JOIN book b ON b.book_id = bv.book_id
         WHERE b.status = 'on_shelf'
           AND b.category_id = 2
         ORDER BY dist ASC
         LIMIT 50) v
 GROUP BY v.book_id
 ORDER BY best_dist
 LIMIT 10;

-- -------------------------------------------------------------
-- Q9 关键词检索：IK 分词全文命中（关键词腿）
-- -------------------------------------------------------------
SELECT bv.book_id,
       MAX(MATCH(bv.content) AGAINST ('科幻 人工智能 未来社会')) AS score
  FROM book_vector bv
  JOIN book b ON b.book_id = bv.book_id
 WHERE MATCH(bv.content) AGAINST ('科幻 人工智能 未来社会') > 0
 GROUP BY bv.book_id
 ORDER BY score DESC
 LIMIT 10;

-- -------------------------------------------------------------
-- Q10 混合检索候选集：两条腿各自 Top-N 后取并集
--     最终加权分数在应用层计算（0.65 向量 + 0.35 关键词）
-- -------------------------------------------------------------
SELECT book_id,
       COUNT(DISTINCT leg) AS hit_legs,
       GROUP_CONCAT(DISTINCT leg ORDER BY leg) AS legs
  FROM (
        SELECT * FROM (
          SELECT bv.book_id, 'vector' AS leg
            FROM book_vector bv
            JOIN book b ON b.book_id = bv.book_id
           WHERE b.status = 'on_shelf'
           ORDER BY cosine_distance(bv.embedding,
                                    (SELECT embedding FROM book_vector WHERE book_id = 9))
           LIMIT 20
        ) v_leg
        UNION ALL
        SELECT * FROM (
          SELECT bv.book_id, 'keyword' AS leg
            FROM book_vector bv
           WHERE MATCH(bv.content) AGAINST ('科幻 人工智能 未来社会') > 0
           ORDER BY MATCH(bv.content) AGAINST ('科幻 人工智能 未来社会') DESC
           LIMIT 20
        ) k_leg
       ) t
 GROUP BY book_id
 ORDER BY hit_legs DESC
 LIMIT 10;

-- -------------------------------------------------------------
-- Q11 索引效果验证：查看查询计划是否命中索引
-- -------------------------------------------------------------
EXPLAIN SELECT book_id, title FROM book WHERE category_id = 1 AND available_copies > 0;
EXPLAIN SELECT loan_id FROM loan WHERE reader_id = 3 AND status = 'borrowing';
