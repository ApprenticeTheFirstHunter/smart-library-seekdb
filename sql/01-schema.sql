-- =============================================================
-- 智能图书馆管理系统  Schema（SeekDB 1.4.0，MySQL 5.7 兼容协议）
-- 说明：业务关系表 + 向量检索表放在同一个库中，借还书事务与
--       向量同步天然处于同一数据库，避免双库最终一致性难题。
-- 执行：python3 scripts/init_db.py  （内部按顺序执行本文件）
-- =============================================================

SET NAMES utf8mb4;

CREATE DATABASE IF NOT EXISTS smartlib
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_general_ci;

USE smartlib;

-- -------------------------------------------------------------
-- 1. 读者 / 用户（管理员与普通读者共用一张表，用 role 区分）
-- -------------------------------------------------------------
DROP TABLE IF EXISTS loan;
DROP TABLE IF EXISTS search_log;
DROP TABLE IF EXISTS audit_log;
DROP TABLE IF EXISTS book_vector;
DROP TABLE IF EXISTS book_author;
DROP TABLE IF EXISTS book;
DROP TABLE IF EXISTS author;
DROP TABLE IF EXISTS category;
DROP TABLE IF EXISTS reader;

CREATE TABLE reader (
  reader_id     INT AUTO_INCREMENT PRIMARY KEY COMMENT '读者主键',
  reader_no     VARCHAR(20)  NOT NULL COMMENT '读者证号/登录账号',
  name          VARCHAR(50)  NOT NULL COMMENT '姓名',
  password_hash VARCHAR(200) NOT NULL COMMENT 'PBKDF2 密码哈希',
  role          VARCHAR(20) NOT NULL DEFAULT 'reader' COMMENT '角色：管理员/读者',
  status        VARCHAR(20) NOT NULL DEFAULT 'active' COMMENT '账号状态：active/frozen',
  max_borrow    INT NOT NULL DEFAULT 5 COMMENT '最大可借数量',
  phone         VARCHAR(20)  DEFAULT NULL,
  email         VARCHAR(100) DEFAULT NULL,
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uk_reader_no (reader_no),
  KEY idx_reader_role (role, status),
  CONSTRAINT chk_reader_max CHECK (max_borrow >= 1 AND max_borrow <= 20),
  CONSTRAINT chk_reader_role CHECK (role IN ('admin','reader')),
  CONSTRAINT chk_reader_status CHECK (status IN ('active','frozen'))
) COMMENT '读者与系统用户';

-- -------------------------------------------------------------
-- 2. 图书类别（自关联，支持二级分类）
-- -------------------------------------------------------------
CREATE TABLE category (
  category_id INT AUTO_INCREMENT PRIMARY KEY,
  name        VARCHAR(50) NOT NULL,
  parent_id   INT DEFAULT NULL,
  sort_no     INT NOT NULL DEFAULT 0,
  description VARCHAR(255) DEFAULT NULL,
  UNIQUE KEY uk_category_name (name),
  KEY idx_category_parent (parent_id),
  CONSTRAINT fk_category_parent FOREIGN KEY (parent_id)
    REFERENCES category (category_id) ON DELETE SET NULL
) COMMENT '图书分类';

-- -------------------------------------------------------------
-- 3. 作者
-- -------------------------------------------------------------
CREATE TABLE author (
  author_id   INT AUTO_INCREMENT PRIMARY KEY,
  name        VARCHAR(80) NOT NULL,
  nationality VARCHAR(40) DEFAULT NULL,
  intro       TEXT,
  UNIQUE KEY uk_author_name (name)
) COMMENT '作者';

-- -------------------------------------------------------------
-- 4. 图书（核心业务表）
--    available_copies 与 total_copies 由借还书事务维护，
--    CHECK 约束保证任何时刻不会出现负数或超借。
-- -------------------------------------------------------------
CREATE TABLE book (
  book_id          INT AUTO_INCREMENT PRIMARY KEY,
  isbn             VARCHAR(20)  NOT NULL,
  title            VARCHAR(200) NOT NULL,
  category_id      INT NOT NULL,
  publisher        VARCHAR(100) DEFAULT NULL,
  publish_year     SMALLINT DEFAULT NULL,
  language         VARCHAR(20) NOT NULL DEFAULT 'zh',
  summary          TEXT COMMENT '内容简介，同时作为向量化语料',
  cover_url        VARCHAR(300) DEFAULT NULL,
  total_copies     INT NOT NULL DEFAULT 1 COMMENT '馆藏总数',
  available_copies INT NOT NULL DEFAULT 1 COMMENT '当前可借数',
  shelf_location   VARCHAR(50) DEFAULT NULL COMMENT '馆藏位置',
  status           VARCHAR(20) NOT NULL DEFAULT 'on_shelf' COMMENT 'on_shelf/off_shelf',
  created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uk_book_isbn (isbn),
  KEY idx_book_category (category_id),
  KEY idx_book_title (title(50)),
  KEY idx_book_avail (status, available_copies),
  FULLTEXT KEY ft_book_text (title, summary) WITH PARSER ik,
  CONSTRAINT fk_book_category FOREIGN KEY (category_id)
    REFERENCES category (category_id),
  CONSTRAINT chk_book_copies CHECK (available_copies >= 0 AND available_copies <= total_copies),
  CONSTRAINT chk_book_year CHECK (publish_year IS NULL OR (publish_year >= 1900 AND publish_year <= 2100)),
  CONSTRAINT chk_book_status CHECK (status IN ('on_shelf','off_shelf'))
) COMMENT '图书';

-- -------------------------------------------------------------
-- 5. 图书-作者 关联（多对多）
-- -------------------------------------------------------------
CREATE TABLE book_author (
  book_id      INT NOT NULL,
  author_id    INT NOT NULL,
  author_order TINYINT NOT NULL DEFAULT 1 COMMENT '第几作者',
  PRIMARY KEY (book_id, author_id),
  KEY idx_ba_author (author_id),
  CONSTRAINT fk_ba_book FOREIGN KEY (book_id)
    REFERENCES book (book_id) ON DELETE CASCADE,
  CONSTRAINT fk_ba_author FOREIGN KEY (author_id)
    REFERENCES author (author_id) ON DELETE CASCADE
) COMMENT '图书作者关联';

-- -------------------------------------------------------------
-- 6. 图书向量块（SeekDB 智能检索的落点）
--    同一本书可有 profile / summary 等多个块；
--    向量列 + HNSW(cosine) 索引；全文索引用于混合检索的 BM25 腿。
--    外键 ON DELETE CASCADE：图书删除后检索数据同步消失。
-- -------------------------------------------------------------
CREATE TABLE book_vector (
  chunk_id    BIGINT AUTO_INCREMENT PRIMARY KEY,
  book_id     INT NOT NULL,
  chunk_type  VARCHAR(20) NOT NULL DEFAULT 'profile' COMMENT 'profile/summary',
  content     TEXT NOT NULL COMMENT '用于生成向量的原文（标题+作者+分类+简介）',
  embedding   VECTOR(512) NOT NULL COMMENT 'bge-small-zh-v1.5 512 维向量',
  model_name  VARCHAR(60) NOT NULL DEFAULT 'BAAI/bge-small-zh-v1.5',
  updated_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_bv_book (book_id),
  FULLTEXT KEY ft_bv_content (content) WITH PARSER ik,
  VECTOR INDEX idx_bv_vec (embedding) WITH (distance=cosine, type=hnsw),
  CONSTRAINT chk_bv_type CHECK (chunk_type IN ('profile','summary')),
  CONSTRAINT fk_bv_book FOREIGN KEY (book_id)
    REFERENCES book (book_id) ON DELETE CASCADE
) COMMENT '图书语义检索向量表';

-- -------------------------------------------------------------
-- 7. 借阅记录
--    active_flag 生成列：借阅中=1，已还/丢失=NULL，
--    与 (reader_id, book_id) 组成唯一键 —— 数据库层面杜绝重复借阅。
-- -------------------------------------------------------------
CREATE TABLE loan (
  loan_id     BIGINT AUTO_INCREMENT PRIMARY KEY,
  reader_id   INT NOT NULL,
  book_id     INT NOT NULL,
  borrow_date DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  due_date    DATETIME NOT NULL COMMENT '应还日期',
  return_date DATETIME DEFAULT NULL,
  renew_count TINYINT NOT NULL DEFAULT 0,
  status      VARCHAR(20) NOT NULL DEFAULT 'borrowing' COMMENT 'borrowing/returned/lost',
  fine        DECIMAL(8,2) NOT NULL DEFAULT 0.00 COMMENT '逾期/赔偿金额',
  operator_id INT DEFAULT NULL COMMENT '经办管理员',
  remark      VARCHAR(200) DEFAULT NULL,
  active_flag TINYINT AS (CASE WHEN status = 'borrowing' THEN 1 ELSE NULL END) STORED,
  UNIQUE KEY uk_loan_active (reader_id, book_id, active_flag),
  KEY idx_loan_reader (reader_id, status),
  KEY idx_loan_book (book_id, borrow_date),
  KEY idx_loan_due (status, due_date),
  CONSTRAINT fk_loan_reader FOREIGN KEY (reader_id) REFERENCES reader (reader_id),
  CONSTRAINT fk_loan_book FOREIGN KEY (book_id) REFERENCES book (book_id),
  CONSTRAINT fk_loan_operator FOREIGN KEY (operator_id) REFERENCES reader (reader_id),
  CONSTRAINT chk_loan_due CHECK (due_date > borrow_date),
  CONSTRAINT chk_loan_fine CHECK (fine >= 0),
  CONSTRAINT chk_loan_renew CHECK (renew_count >= 0 AND renew_count <= 3),
  CONSTRAINT chk_loan_status CHECK (status IN ('borrowing','returned','lost'))
) COMMENT '借阅记录';

-- -------------------------------------------------------------
-- 8. 智能检索日志（用于效果统计与演示，不影响主流程）
-- -------------------------------------------------------------
CREATE TABLE search_log (
  search_id    BIGINT AUTO_INCREMENT PRIMARY KEY,
  reader_id    INT DEFAULT NULL,
  query_text   VARCHAR(300) NOT NULL,
  filters      VARCHAR(300) DEFAULT NULL,
  result_count INT NOT NULL DEFAULT 0,
  top_book_id  INT DEFAULT NULL,
  duration_ms  INT NOT NULL DEFAULT 0,
  created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_search_time (created_at),
  KEY idx_search_reader (reader_id)
) COMMENT '语义检索日志';

-- -------------------------------------------------------------
-- 9. 操作审计日志（管理员操作、异常拒绝记录）
-- -------------------------------------------------------------
CREATE TABLE audit_log (
  log_id      BIGINT AUTO_INCREMENT PRIMARY KEY,
  reader_id   INT DEFAULT NULL,
  action      VARCHAR(40) NOT NULL,
  target_type VARCHAR(30) DEFAULT NULL,
  target_id   VARCHAR(40) DEFAULT NULL,
  result      VARCHAR(20) NOT NULL DEFAULT 'success' COMMENT 'success/denied/failed',
  detail      VARCHAR(500) DEFAULT NULL,
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_audit_time (created_at),
  CONSTRAINT chk_audit_result CHECK (result IN ('success','denied','failed')),
  KEY idx_audit_action (action, result)
) COMMENT '操作审计日志';
