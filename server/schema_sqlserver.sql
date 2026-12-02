CREATE TABLE dbo.applied_migrations (
 name nvarchar(200) COLLATE Latin1_General_100_BIN2 NOT NULL PRIMARY KEY
);
CREATE TABLE dbo.users (
 id bigint IDENTITY(1,1) PRIMARY KEY,
 login nvarchar(100) NOT NULL,
 login_key nvarchar(256) COLLATE Latin1_General_100_BIN2 NOT NULL UNIQUE,
 password_hash nvarchar(256) NOT NULL,
 created_at nvarchar(40) NOT NULL,
 last_login nvarchar(40) NULL,
 is_admin bit NOT NULL DEFAULT (0),
 style nvarchar(10) COLLATE Latin1_General_100_BIN2 NOT NULL DEFAULT ('green')
   CHECK (style IN ('green','lilac','night'))
);
CREATE TABLE dbo.sessions (
 token_hash nvarchar(64) COLLATE Latin1_General_100_BIN2 NOT NULL PRIMARY KEY,
 user_id bigint NOT NULL REFERENCES dbo.users(id) ON DELETE CASCADE,
 expires bigint NOT NULL,
 admin_open bit NOT NULL DEFAULT (0)
);
CREATE TABLE dbo.admin_unlocks (
 user_id bigint NOT NULL PRIMARY KEY REFERENCES dbo.users(id) ON DELETE CASCADE
);
CREATE TABLE dbo.user_dark_styles (
 user_id bigint NOT NULL PRIMARY KEY REFERENCES dbo.users(id) ON DELETE CASCADE,
 style nvarchar(30) NOT NULL
);
CREATE TABLE dbo.usage_time (
 user_id bigint NOT NULL PRIMARY KEY REFERENCES dbo.users(id) ON DELETE CASCADE,
 total_ms bigint NOT NULL,
 last_seen_ms bigint NOT NULL
);
CREATE TABLE dbo.messages (
 id bigint IDENTITY(1,1) PRIMARY KEY,
 user_id bigint NOT NULL REFERENCES dbo.users(id) ON DELETE CASCADE,
 text nvarchar(max) NOT NULL,
 sender nvarchar(10) COLLATE Latin1_General_100_BIN2 NOT NULL CHECK (sender IN ('user','support')),
 created_at nvarchar(40) NOT NULL
);
CREATE TABLE dbo.activity (
 id bigint IDENTITY(1,1) PRIMARY KEY,
 user_id bigint NOT NULL REFERENCES dbo.users(id) ON DELETE CASCADE,
 action nvarchar(100) NOT NULL,
 created_at nvarchar(40) NOT NULL
);
CREATE TABLE dbo.results (
 user_id bigint NOT NULL PRIMARY KEY REFERENCES dbo.users(id) ON DELETE CASCADE,
 date nvarchar(10) COLLATE Latin1_General_100_BIN2 NOT NULL,
 score smallint NOT NULL CHECK (score BETWEEN 1 AND 10),
 note nvarchar(max) NOT NULL DEFAULT ('')
);
CREATE TABLE dbo.daily_results (
 user_id bigint NOT NULL REFERENCES dbo.users(id) ON DELETE CASCADE,
 date nvarchar(10) COLLATE Latin1_General_100_BIN2 NOT NULL,
 score smallint NOT NULL CHECK (score BETWEEN 1 AND 10),
 note nvarchar(max) NOT NULL DEFAULT (''),
 PRIMARY KEY (user_id,date)
);
CREATE INDEX messages_user ON dbo.messages(user_id,id);
CREATE INDEX activity_user ON dbo.activity(user_id,id);
