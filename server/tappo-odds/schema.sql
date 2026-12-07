-- tappo-odds 用的表（鸣潮 Tappo 自动开箱工具「社区总概率」的服务端）。每个贡献者一行：
--   contributor  去敏导出里的贡献者编号（16 位小写十六进制）
--   received     服务器收到这份导出的那一天（北京时间）
--   data         导出里约定的 11 个字段（JSON）
-- 在云开发环境的 PostgreSQL 里执行一次。用 CloudBase 的 AI 工具时对应
-- managePgDatabase(action="applyMigration")，步骤见 README「部署」。

CREATE TABLE public.tappo_submissions (
  contributor text PRIMARY KEY CHECK (contributor ~ '^[0-9a-f]{16}$'),
  received    date NOT NULL,
  data        jsonb NOT NULL
);

-- 打开行级安全，并且不设任何策略：这个平台默认让匿名用户能读新建的表，这一句把网页 / 小程序端
-- （anon、authenticated）挡在外面，只有带密钥的服务端（service_role）能读写。密钥只放在云函数的环境变量里。
ALTER TABLE public.tappo_submissions ENABLE ROW LEVEL SECURITY;

-- 再把平台默认发给这两个客户端角色的权限直接收掉：就算以后有人误加了策略，外面也碰不到这张表
REVOKE ALL ON TABLE public.tappo_submissions FROM anon, authenticated;
